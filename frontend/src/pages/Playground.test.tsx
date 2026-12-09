import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Playground from './Playground'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), put: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const agentList = [
  { id: 'agent-1', name: 'Research Analyst' },
  { id: 'agent-2', name: 'Brief Writer' },
]

const teamList = [
  {
    id: 'team-1', name: 'Brief Team', description: 'research then write',
    supervisor_agent_id: 'agent-1',
    members: [
      { agent_id: 'agent-1', agent_name: 'Research Analyst', role: 'researcher', tool_name: 'delegate_to_researcher' },
    ],
    routing_mode: 'supervisor', max_handoffs: 10, max_retries_per_member: 1,
    created_at: '2026-12-05T00:00:00Z',
  },
]

const orchestratorList = [
  {
    id: 'orch-1', name: 'Research Pipeline', description: 'research then write, in order',
    strategy: 'sequential', max_handoffs: 10, max_retries_per_member: 1,
    supervisor_agent_id: null,
    members: [
      { agent_id: 'agent-1', agent_name: 'Research Analyst', role: 'researcher' },
      { agent_id: 'agent-2', agent_name: 'Brief Writer', role: 'writer' },
    ],
    created_at: '2026-12-06T00:00:00Z',
  },
]

const tracePayload = {
  run_id: 'run-1',
  agent_id: 'agent-1',
  agent_name: 'Research Analyst',
  status: 'completed',
  input: 'hello',
  output: 'Here is the brief.',
  usage: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, cost_usd: 0.002 },
  steps: [
    {
      seq: 1, kind: 'tool', name: 'web-search', status: 'completed',
      tool_name: 'web-search', prompt_tokens: 40, completion_tokens: 10,
      cost_usd: 0.001, duration_ms: 850,
    },
    {
      seq: 2, kind: 'model', name: 'deepseek/deepseek-v4-flash', status: 'completed',
      model: 'deepseek/deepseek-v4-flash', prompt_tokens: 60, completion_tokens: 40,
      cost_usd: 0.0005, duration_ms: 1200,
    },
  ],
  created_at: '2026-12-06T00:00:00Z',
}

/** A fake SSE response: the frames ChatInterface reads with getReader(). */
function sseResponse(frames: Record<string, unknown>[]): Response {
  const text = frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join('')
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text))
      controller.close()
    },
  })
  return new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } })
}

const agentFrames = [
  { type: 'run_started', run_id: 'run-1', session_id: 'sess-1', agent_id: 'agent-1', status: 'running' },
  { type: 'tool_call_started', run_id: 'run-1', tool: 'web-search', args: { query: 'fusion' } },
  { type: 'tool_call_completed', run_id: 'run-1', tool: 'web-search', ok: true, attempts: 1, output: 'ITER plans first plasma in the 2030s' },
  { type: 'model_delta', run_id: 'run-1', content: 'Here is the brief.', model: 'deepseek/deepseek-v4-flash' },
  {
    type: 'run_completed', run_id: 'run-1', session_id: 'sess-1', status: 'completed',
    output: 'Here is the brief.',
    usage: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, cost_usd: 0.002 },
  },
]

function renderPlayground(route = '/playground') {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <QueryClientProvider client={queryClient}>
        <Playground />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

function mockLists() {
  ;(api.get as any).mockImplementation((url: string) => {
    if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agentList })
    if (url === '/workspaces/ws1/orchestrators') return Promise.resolve({ data: { orchestrators: orchestratorList, total: 1 } })
    if (url === '/workspaces/ws1/teams') return Promise.resolve({ data: { teams: teamList, total: 1 } })
    if (url === '/workspaces/ws1/agents/agent-1/runs/run-1') return Promise.resolve({ data: tracePayload })
    if (url === '/workspaces/ws1/orchestrators/orch-1/runs/run-1') return Promise.resolve({ data: tracePayload })
    if (url === '/workspaces/ws1/teams/team-1/runs/run-1') return Promise.resolve({ data: tracePayload })
    return Promise.resolve({ data: [] })
  })
}

describe('Playground', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A' } as never })
    queryClient.clear()
    vi.clearAllMocks()
    mockLists()
    vi.stubGlobal('fetch', vi.fn())
  })

  it('lists agents from the live query and preselects the first', async () => {
    renderPlayground()
    const select = await screen.findByLabelText('Agent to test')
    await waitFor(() => expect(select).toHaveValue('agent-1'))
    expect(within(select as HTMLElement).getByText('Research Analyst')).toBeInTheDocument()
    expect(within(select as HTMLElement).getByText('Brief Writer')).toBeInTheDocument()
  })

  it('switching to team kind lists teams from the live query', async () => {
    const user = userEvent.setup()
    renderPlayground()
    await screen.findByLabelText('Agent to test')
    await user.click(screen.getByRole('tab', { name: /Super-agent/ }))
    const select = await screen.findByLabelText('Team to test')
    await waitFor(() => expect(select).toHaveValue('team-1'))
    expect(within(select as HTMLElement).getByText('Brief Team')).toBeInTheDocument()
    // A team only supervises; the orchestrator is its own kind now.
    expect(screen.getByText(/A team only supervises/i)).toBeInTheDocument()
  }, 30000)

  it('switching to orchestrator kind lists orchestrators from the live query', async () => {
    const user = userEvent.setup()
    renderPlayground()
    await screen.findByLabelText('Agent to test')
    await user.click(screen.getByRole('tab', { name: /^Orchestrator$/ }))
    const select = await screen.findByLabelText('Orchestrator to test')
    await waitFor(() => expect(select).toHaveValue('orch-1'))
    expect(within(select as HTMLElement).getByText('Research Pipeline')).toBeInTheDocument()
    expect(screen.getByText(/supervisor delegates, sequential runs in order/i)).toBeInTheDocument()
  }, 30000)

  it('deep link preselects the team', async () => {
    renderPlayground('/playground?type=team&teamId=team-1')
    const select = await screen.findByLabelText('Team to test')
    await waitFor(() => expect(select).toHaveValue('team-1'))
  })

  it('deep link preselects the orchestrator', async () => {
    renderPlayground('/playground?type=orchestrator&orchestratorId=orch-1')
    const select = await screen.findByLabelText('Orchestrator to test')
    await waitFor(() => expect(select).toHaveValue('orch-1'))
  })

  it('guest sees the sign-in empty state, not the chat', async () => {
    useAuthStore.setState({ isAuthenticated: false, user: null })
    renderPlayground()
    expect(await screen.findByText('Sign in to test your agents')).toBeInTheDocument()
    expect(screen.queryByPlaceholderText('Type a message...')).not.toBeInTheDocument()
  })

  it('agent chat streams tool calls into the inspector and fetches the stored trace on completion', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.mocked(fetch)
    fetchMock.mockResolvedValue(sseResponse(agentFrames))
    renderPlayground()
    await screen.findByPlaceholderText('Type a message...')

    await user.type(screen.getByPlaceholderText('Type a message...'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    // The run goes through the agent runs API, not the gateway.
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/workspaces/ws1/agents/agent-1/runs'),
        expect.objectContaining({ method: 'POST' }),
      )
    })

    // Live tool call: args and result visible in the inspector as the
    // run streams. (The tool name itself appears twice once the stored
    // trace lands: live row plus trace step. Asserted below.)
    const inspector = await screen.findByTestId('run-inspector')
    expect(await within(inspector).findByText(/"query":"fusion"/)).toBeInTheDocument()
    expect(await within(inspector).findByText(/ITER plans first plasma/)).toBeInTheDocument()

    // Completion usage from the run_completed event.
    expect(await within(inspector).findByText('150 tokens')).toBeInTheDocument()
    expect(within(inspector).getByText('$0.00200')).toBeInTheDocument()

    // The inspector then fetches the stored trace from the same
    // GET .../runs/{runId} payload RunList uses, and renders the
    // per-step tokens and cost from it: the numbers agree with the
    // Dashboard and Telemetry because they read the same run store.
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/workspaces/ws1/agents/agent-1/runs/run-1')
    })
    expect(await within(inspector).findByText('Stored trace')).toBeInTheDocument()
    expect(within(inspector).getByText('$0.00100')).toBeInTheDocument()
    expect(within(inspector).getByText('50 tokens')).toBeInTheDocument()
    // The tool name shows in both the live row and the stored trace step.
    expect(within(inspector).getAllByText('web-search')).toHaveLength(2)
  }, 30000)

  it('switching kind switches the run endpoint to the team runs API', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.mocked(fetch)
    fetchMock.mockResolvedValue(sseResponse(agentFrames))
    renderPlayground()
    await screen.findByLabelText('Agent to test')
    await user.click(screen.getByRole('tab', { name: /Super-agent/ }))
    await screen.findByLabelText('Team to test')
    await screen.findByPlaceholderText('Type a message...')

    await user.type(screen.getByPlaceholderText('Type a message...'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/workspaces/ws1/teams/team-1/runs'),
        expect.objectContaining({ method: 'POST' }),
      )
    })
  }, 30000)

  it('switching kind switches the run endpoint to the orchestrator runs API', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.mocked(fetch)
    fetchMock.mockResolvedValue(sseResponse(agentFrames))
    renderPlayground()
    await screen.findByLabelText('Agent to test')
    await user.click(screen.getByRole('tab', { name: /^Orchestrator$/ }))
    await screen.findByLabelText('Orchestrator to test')
    await screen.findByPlaceholderText('Type a message...')

    await user.type(screen.getByPlaceholderText('Type a message...'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/workspaces/ws1/orchestrators/orch-1/runs'),
        expect.objectContaining({ method: 'POST' }),
      )
    })
    // Completion still pulls the stored trace from the orchestrator runs
    // API, the same PublicRun payload the Orchestrators page reads.
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/workspaces/ws1/orchestrators/orch-1/runs/run-1')
    })
  }, 30000)

  it('a paused run offers Approve in the inspector and the bubble, and deciding resumes it', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.mocked(fetch)
    const pausedFrames = [
      { type: 'run_started', run_id: 'run-1', session_id: 'sess-1', agent_id: 'agent-1', status: 'running' },
      { type: 'run_paused', run_id: 'run-1', session_id: 'sess-1', status: 'awaiting_approval', pending_approval: { tool: 'calculator', tool_call_id: 'call-1', args: {}, reason: 'write tool' } },
    ]
    fetchMock.mockResolvedValue(sseResponse(pausedFrames))
    ;(api.post as any).mockResolvedValue({
      data: {
        run_id: 'run-1', session_id: 'sess-1', status: 'completed',
        output: 'Resumed answer.',
        usage: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, cost_usd: 0.002 },
      },
    })
    renderPlayground()
    await screen.findByPlaceholderText('Type a message...')

    await user.type(screen.getByPlaceholderText('Type a message...'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    const inspector = await screen.findByTestId('run-inspector')
    expect(await within(inspector).findByText('Paused, waiting for approval')).toBeInTheDocument()
    // Both surfaces offer the decision; neither renders it as an error.
    expect(screen.getByTestId('chat-run-approve')).toBeInTheDocument()
    expect(screen.queryByText(/Error: Run paused/)).not.toBeInTheDocument()

    // The paused run fetches its trace too: the steps so far and the
    // approval the run is waiting on are worth reading while it waits.
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/workspaces/ws1/agents/agent-1/runs/run-1')
    })

    await user.click(within(inspector).getByTestId('run-inspector-approve'))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/agents/agent-1/runs/run-1/continue',
        { decision: 'approve' },
      )
    })
    // The run completes: the inspector moves on and fetches the trace,
    // and the bubble's stale buttons clear with it.
    expect(await within(inspector).findByText('Done')).toBeInTheDocument()
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/workspaces/ws1/agents/agent-1/runs/run-1')
    })
    await waitFor(() => {
      expect(screen.queryByTestId('chat-run-approve')).not.toBeInTheDocument()
    })
  }, 30000)

  it('an orchestrator continue that answers 202 shows running, not an approval failure', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.mocked(fetch)
    // The orchestrator run parks on an approval, then the continue
    // endpoint answers 202: the resume runs in the background, so the
    // inspector must show running and wait for the stream, not report
    // the approval as failed.
    const pausedFrames = [
      { type: 'run_started', run_id: 'run-1', session_id: 'sess-1', orchestrator_id: 'orch-1', status: 'running' },
      { type: 'run_paused', run_id: 'run-1', session_id: 'sess-1', status: 'awaiting_approval', pending_approval: { tool: 'calculator', tool_call_id: 'call-1', args: {}, reason: 'write tool' } },
    ]
    fetchMock.mockResolvedValue(sseResponse(pausedFrames))
    ;(api.post as any).mockResolvedValue({
      data: { run_id: 'run-1', session_id: 'sess-1', status: 'running' },
    })
    renderPlayground()
    await screen.findByLabelText('Agent to test')
    await user.click(screen.getByRole('tab', { name: /^Orchestrator$/ }))
    await screen.findByLabelText('Orchestrator to test')
    await screen.findByPlaceholderText('Type a message...')

    await user.type(screen.getByPlaceholderText('Type a message...'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    const inspector = await screen.findByTestId('run-inspector')
    expect(await within(inspector).findByText('Paused, waiting for approval')).toBeInTheDocument()
    expect(screen.getByTestId('chat-run-approve')).toBeInTheDocument()

    await user.click(within(inspector).getByTestId('run-inspector-approve'))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/orchestrators/orch-1/runs/run-1/continue',
        { decision: 'approve' },
      )
    })
    // 202 means accepted and running in the background: the inspector
    // moves to running, the stale approve buttons clear, and no
    // failure toast appears. The stream carries the final outcome.
    expect(await within(inspector).findByText('running')).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.queryByTestId('chat-run-approve')).not.toBeInTheDocument()
    })
    expect(screen.queryByText(/Approval failed/)).not.toBeInTheDocument()
  }, 30000)

  it('a cancelled run shows cancelled with its usage, not failed', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.mocked(fetch)
    const cancelledFrames = [
      { type: 'run_started', run_id: 'run-1', session_id: 'sess-1', agent_id: 'agent-1', status: 'running' },
      {
        type: 'run_failed', run_id: 'run-1', session_id: 'sess-1', status: 'cancelled',
        error: 'Run cancelled.',
        usage: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, cost_usd: 0.002 },
      },
    ]
    fetchMock.mockResolvedValue(sseResponse(cancelledFrames))
    renderPlayground()
    await screen.findByPlaceholderText('Type a message...')

    await user.type(screen.getByPlaceholderText('Type a message...'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    const inspector = await screen.findByTestId('run-inspector')
    // Cancelled reads as cancelled, never as failed: the event carries
    // status cancelled and the inspector shows the step as Cancelled.
    expect(await within(inspector).findByText('Cancelled')).toBeInTheDocument()
    expect(within(inspector).queryByText(/Failed/)).not.toBeInTheDocument()
    // The run spent real tokens before it ended, and the failed event
    // carries its usage now, so the numbers show.
    expect(await within(inspector).findByText('150 tokens')).toBeInTheDocument()
    expect(within(inspector).getByText('$0.00200')).toBeInTheDocument()
    // And the trace still loads.
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/workspaces/ws1/agents/agent-1/runs/run-1')
    })
  }, 30000)

  it('a stream that ends with no terminal event reconciles the inspector with the stored run', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.mocked(fetch)
    // The launch squad failure: the orchestrator stream replays steps
    // and waits at most 60s, then ends with no terminal event while
    // the run is still going. The chat already showed the failure
    // from a failed handoff, but the inspector sat on Running.
    const stuckFrames = [
      { type: 'run_started', run_id: 'run-1', session_id: 'sess-1', orchestrator_id: 'orch-1', status: 'running' },
      { type: 'tool_call_completed', run_id: 'run-1', tool: 'delegate_to_web_researcher', ok: false, attempts: 2, output: 'All providers unavailable' },
    ]
    fetchMock.mockResolvedValue(sseResponse(stuckFrames))
    let runCalls = 0
    const failedTrace = {
      ...tracePayload, status: 'failed', output: null, error_message: 'all members failed',
    }
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agentList })
      if (url === '/workspaces/ws1/orchestrators') return Promise.resolve({ data: { orchestrators: orchestratorList, total: 1 } })
      if (url === '/workspaces/ws1/teams') return Promise.resolve({ data: { teams: teamList, total: 1 } })
      if (url === '/workspaces/ws1/orchestrators/orch-1/runs/run-1') {
        runCalls += 1
        // The stored row is still running on the first polls, then the
        // backend finishes it as failed once every member has failed.
        if (runCalls < 3) return Promise.resolve({ data: { ...tracePayload, status: 'running' } })
        return Promise.resolve({ data: failedTrace })
      }
      return Promise.resolve({ data: [] })
    })
    renderPlayground()
    await screen.findByLabelText('Agent to test')
    await user.click(screen.getByRole('tab', { name: /^Orchestrator$/ }))
    await screen.findByLabelText('Orchestrator to test')
    await screen.findByPlaceholderText('Type a message...')

    await user.type(screen.getByPlaceholderText('Type a message...'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    const inspector = await screen.findByTestId('run-inspector')
    // The stream ended with no terminal event, so the inspector starts
    // on Running even though the chat already showed the handoff error.
    expect(await within(inspector).findByText('running')).toBeInTheDocument()

    // The reconcile polls the stored run and reports its terminal
    // state as if the event had streamed: the inspector reaches
    // Failed, with the run-level error, and the stored trace loads.
    await waitFor(() => {
      expect(within(inspector).getByText('Failed: all members failed')).toBeInTheDocument()
    }, { timeout: 15000 })
    expect(within(inspector).queryByText('running')).not.toBeInTheDocument()
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith('/workspaces/ws1/orchestrators/orch-1/runs/run-1')
    })
    expect(await within(inspector).findByText('Stored trace')).toBeInTheDocument()
  }, 30000)

  it('switching kind keeps the last-picked target of each kind', async () => {
    const user = userEvent.setup()
    renderPlayground()
    const agentSelect = await screen.findByLabelText('Agent to test')
    await waitFor(() => expect(agentSelect).toHaveValue('agent-1'))
    // Pick the second agent, then switch away and back: the second
    // agent is still picked instead of resetting to the first.
    await user.selectOptions(agentSelect, 'agent-2')
    await waitFor(() => expect(agentSelect).toHaveValue('agent-2'))
    await user.click(screen.getByRole('tab', { name: /^Orchestrator$/ }))
    await screen.findByLabelText('Orchestrator to test')
    await user.click(screen.getByRole('tab', { name: /^Agent$/ }))
    const agentSelectAgain = await screen.findByLabelText('Agent to test')
    await waitFor(() => expect(agentSelectAgain).toHaveValue('agent-2'))
  }, 30000)

  it('says so in the inspector when the stored trace fetch fails', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.mocked(fetch)
    fetchMock.mockResolvedValue(sseResponse(agentFrames))
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/agents/agent-1/runs/run-1') return Promise.reject(new Error('trace store down'))
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: agentList })
      if (url === '/workspaces/ws1/orchestrators') return Promise.resolve({ data: { orchestrators: orchestratorList, total: 1 } })
      if (url === '/workspaces/ws1/teams') return Promise.resolve({ data: { teams: teamList, total: 1 } })
      return Promise.resolve({ data: [] })
    })
    renderPlayground()
    await screen.findByPlaceholderText('Type a message...')

    await user.type(screen.getByPlaceholderText('Type a message...'), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    const inspector = await screen.findByTestId('run-inspector')
    // The streamed events are still the record of the run, with a
    // note that the stored trace did not load.
    expect(await within(inspector).findByText('150 tokens')).toBeInTheDocument()
    expect(await within(inspector).findByText('Full trace unavailable, showing live events.')).toBeInTheDocument()
    expect(within(inspector).queryByText('Stored trace')).not.toBeInTheDocument()
  }, 30000)

  it('shows the create-agent empty state when the workspace has no agents', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/agents/') return Promise.resolve({ data: [] })
      if (url === '/workspaces/ws1/orchestrators') return Promise.resolve({ data: { orchestrators: [], total: 0 } })
      if (url === '/workspaces/ws1/teams') return Promise.resolve({ data: { teams: [], total: 0 } })
      return Promise.resolve({ data: [] })
    })
    renderPlayground()
    expect(await screen.findByText('No agents yet')).toBeInTheDocument()
    expect(screen.getByText('Create an agent')).toBeInTheDocument()
  })
})

