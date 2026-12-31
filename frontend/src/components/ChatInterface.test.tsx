import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import ChatInterface from './ChatInterface'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderChat() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <ChatInterface title="Test Chat" placeholder="Type a message..." />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('ChatInterface', () => {
  beforeEach(() => {
    // Chat through the MCP gateway is signed-in-only; guests get the demo
    // chat instead. These tests simulate a signed-in user.
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A' },
    })
    vi.clearAllMocks()
    queryClient.clear()
    window.localStorage.clear()
  })

  it('renders the welcome message and configured provider', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [
        { provider: 'openai', default_model: 'gpt-4o-mini', is_configured: true },
        { provider: 'deepseek', default_model: 'deepseek-chat', is_configured: true },
      ],
    })
    renderChat()
    expect(await screen.findByText(/hello! i'm an ai assistant/i)).toBeInTheDocument()
    expect(await screen.findByRole('combobox')).toBeInTheDocument()
    expect(await screen.findByDisplayValue('gpt-4o-mini')).toBeInTheDocument()
  })

  it('sends a message and renders the assistant reply', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ provider: 'openai', default_model: 'gpt-4o-mini', is_configured: true }],
    })
    ;(api.post as any).mockResolvedValue({
      data: {
        choices: [{ message: { content: 'Hello back!' } }],
        model: 'gpt-4o-mini',
        provider: 'openai',
        usage: { prompt_tokens: 5, completion_tokens: 3, total_tokens: 8 },
      },
    })

    const user = userEvent.setup()
    renderChat()

    const input = await screen.findByPlaceholderText('Type a message...')
    await user.type(input, 'hello{enter}')

    expect(await screen.findByText('Hello back!')).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledWith('/mcp/chat/completions', expect.objectContaining({
      model: 'gpt-4o-mini',
      messages: expect.arrayContaining([
        { role: 'user', content: 'hello' },
      ]),
    }))
  })

  it('disables input until a provider is configured', async () => {
    ;(api.get as any).mockResolvedValue({ data: [] })
    renderChat()
    const input = await screen.findByPlaceholderText('Configure a provider first...')
    expect(input).toBeDisabled()
    // The no-provider state links to provider setup instead of dead-ending.
    // (findByRole, not getByRole: the link only appears once the provider
    // fetch has settled, while the input is disabled from the first render.)
    expect(await screen.findByRole('link', { name: /configure a provider first/i })).toHaveAttribute('href', '/providers')
  })

  it('says the fetch failed (with a retry) instead of blaming the setup', async () => {
    // Regression: a failed provider fetch used to render exactly like
    // "no provider configured", so a blip during sign-in left the chat
    // dead with a message blaming the user's setup.
    ;(api.get as any).mockRejectedValue(new Error('network down'))
    renderChat()
    expect(await screen.findByText(/could not load providers/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /try again/i })).toBeInTheDocument()
    expect(screen.queryByText(/no provider configured yet/i)).not.toBeInTheDocument()
    const input = screen.getByPlaceholderText('Configure a provider first...')
    expect(input).toBeDisabled()
  })

  it('enables chat from a workspace provider override when the instance list is empty', async () => {
    // A workspace with its own key routes fine on the backend, so the
    // chat must not demand an instance-level provider first.
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1/providers') {
        return Promise.resolve({
          data: [{ provider: 'openai', is_active: true, default_model: 'gpt-4o-mini' }],
        })
      }
      return Promise.resolve({ data: [] })
    })
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Test Chat" placeholder="Type a message..." workspaceId="ws-1" />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    const input = await screen.findByPlaceholderText('Type a message...')
    expect(input).not.toBeDisabled()
    expect(screen.queryByText(/no provider configured yet/i)).not.toBeInTheDocument()
  })

  it('does not yank the message list to the bottom on mount', async () => {
    // Regression: the list used to force-scroll to the bottom on every
    // render including mount, so opening a chat with a long reply landed
    // mid-message with its start sliced off behind the header.
    ;(api.get as any).mockResolvedValue({
      data: [{ provider: 'openai', default_model: 'gpt-4o-mini', is_configured: true }],
    })
    renderChat()
    const list = screen.getByTestId('chat-messages')
    const scrollTo = vi.fn()
    list.scrollTo = scrollTo as any
    expect(await screen.findByRole('combobox')).toBeInTheDocument()
    expect(scrollTo).not.toHaveBeenCalled()
  })

  it('scrolls to the newest message after sending', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ provider: 'openai', default_model: 'gpt-4o-mini', is_configured: true }],
    })
    ;(api.post as any).mockResolvedValue({
      data: {
        choices: [{ message: { content: 'Hello back!' } }],
        model: 'gpt-4o-mini',
        provider: 'openai',
        usage: { prompt_tokens: 5, completion_tokens: 3, total_tokens: 8 },
      },
    })
    const user = userEvent.setup()
    renderChat()
    const list = screen.getByTestId('chat-messages')
    const scrollTo = vi.fn()
    list.scrollTo = scrollTo as any
    const input = await screen.findByPlaceholderText('Type a message...')
    await user.type(input, 'hello{enter}')
    expect(await screen.findByText('Hello back!')).toBeInTheDocument()
    expect(scrollTo).toHaveBeenCalled()
  })

  it('shows the full model name as a tooltip when the select truncates it', async () => {
    // Long model names (deepseek/deepseek-v4-flash) are truncated in the
    // narrow select; the full name must be reachable on hover.
    ;(api.get as any).mockImplementation((url: string) => {
      if (typeof url === 'string' && url.startsWith('/mcp/models')) {
        return Promise.resolve({ data: { models: [{ model_name: 'deepseek/deepseek-v4-flash' }] } })
      }
      return Promise.resolve({
        data: [{ provider: 'agentrouter', default_model: 'deepseek/deepseek-v4-flash', is_configured: true }],
      })
    })
    renderChat()
    // Wait for the provider load to pick the agentrouter default model.
    // The model field first renders as a text input (no provider picked
    // yet) and is replaced by the select once the provider loads, so
    // re-query the label after the value settles.
    await screen.findByDisplayValue('deepseek/deepseek-v4-flash')
    // The field starts as a text input and becomes the select once the
    // live model list lands; wait for the select before asserting on it.
    await waitFor(() => expect(screen.getByLabelText('Model').tagName).toBe('SELECT'))
    const modelSelect = screen.getByLabelText('Model')
    expect(modelSelect).toHaveAttribute('title', 'deepseek/deepseek-v4-flash')
    expect(modelSelect).toHaveDisplayValue('deepseek/deepseek-v4-flash')
  })

  it('lists live models from /mcp/models instead of a hardcoded map', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (typeof url === 'string' && url.startsWith('/mcp/models')) {
        return Promise.resolve({ data: { models: [{ model_name: 'gpt-4o' }, { model_name: 'gpt-4-turbo' }] } })
      }
      return Promise.resolve({
        data: [{ provider: 'openai', default_model: null, is_configured: true }],
      })
    })
    renderChat()
    // No configured default, and the chat's fallback model is not in
    // the live list: the first live model is picked, not a hardcoded one.
    await screen.findByDisplayValue('gpt-4o')
    await waitFor(() => expect(screen.getByLabelText('Model').tagName).toBe('SELECT'))
    const modelSelect = screen.getByLabelText('Model')
    expect(modelSelect).toHaveDisplayValue('gpt-4o')
  })

  it('lets the message input shrink inside its flex row', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ provider: 'openai', default_model: 'gpt-4o-mini', is_configured: true }],
    })
    renderChat()
    const input = await screen.findByPlaceholderText('Type a message...')
    expect(input.className).toContain('min-w-0')
  })

  it('clears the chat history', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ provider: 'openai', default_model: 'gpt-4o-mini', is_configured: true }],
    })
    const user = userEvent.setup()
    renderChat()

    const input = await screen.findByPlaceholderText('Type a message...')
    await user.type(input, 'first message')
    await user.click(screen.getByTitle('Clear chat'))

    expect(await screen.findByText(/chat cleared!/i)).toBeInTheDocument()
  })

  it('agent chat posts to the runs API, not the MCP gateway', async () => {
    // AgentDetail passes agentId: the chat tab must use the same runs API
    // as execute, with the sync fallback on the same endpoint.
    ;(api.post as any).mockResolvedValue({
      data: { run_id: 'run-1', session_id: 'sess-1', status: 'completed', output: 'Ran it!' },
    })
    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    const input = await screen.findByPlaceholderText('Type a message...')
    expect(input).not.toBeDisabled()
    await user.type(input, 'do the thing{enter}')

    expect(await screen.findByText('Ran it!')).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/agents/agent-1/runs', expect.objectContaining({
      input: 'do the thing',
      mode: 'sync',
    }))
    expect(api.post).not.toHaveBeenCalledWith('/mcp/chat/completions', expect.anything())
  })

  it('a paused run shows Approve/Reject in the bubble instead of an error', async () => {
    const sse = [
      'event: RunStarted\ndata: {"type":"run_started","run_id":"run-9","session_id":"sess-9"}\n\n',
      'event: RunPaused\ndata: {"type":"run_paused","run_id":"run-9","session_id":"sess-9","status":"awaiting_approval","pending_approval":{"tool":"calculator","tool_call_id":"call-1","args":{},"reason":"write tool"}}\n\n',
    ].join('')
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(sse))
        controller.close()
      },
    })
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, body: stream })
    vi.stubGlobal('fetch', fetchMock)
    ;(api.post as any).mockResolvedValue({
      data: {
        run_id: 'run-9', session_id: 'sess-9', status: 'completed',
        output: 'Done after approval',
        usage: { prompt_tokens: 5, completion_tokens: 3, total_tokens: 8, cost_usd: 0.0001 },
      },
    })

    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    const input = await screen.findByPlaceholderText('Type a message...')
    await user.type(input, 'hi{enter}')

    // The pause names the tool and offers the decision here: no
    // "Error: Run paused" bubble and no error toast.
    expect(await screen.findByText(/Run paused/)).toBeInTheDocument()
    expect(screen.getByText(/calculator.*needs your approval/)).toBeInTheDocument()
    expect(screen.queryByText(/Error: Run paused/)).not.toBeInTheDocument()
    expect(screen.getByTestId('chat-run-approve')).toBeInTheDocument()
    expect(screen.getByTestId('chat-run-reject')).toBeInTheDocument()

    await user.click(screen.getByTestId('chat-run-approve'))
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws-1/agents/agent-1/runs/run-9/continue',
      { decision: 'approve' },
    )
    expect(await screen.findByText('Done after approval')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-run-approve')).not.toBeInTheDocument()
    vi.unstubAllGlobals()
  })

  it('agent chat streams run events from the runs API', async () => {
    const sse = [
      'event: RunStarted\ndata: {"type":"run_started","run_id":"run-9","session_id":"sess-9"}\n\n',
      'event: ModelDelta\ndata: {"type":"model_delta","content":"Hello "}\n\n',
      'event: ModelDelta\ndata: {"type":"model_delta","content":"back!"}\n\n',
      'event: RunCompleted\ndata: {"type":"run_completed","run_id":"run-9","session_id":"sess-9","status":"completed"}\n\n',
    ].join('')
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(sse))
        controller.close()
      },
    })
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, body: stream })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    const input = await screen.findByPlaceholderText('Type a message...')
    await user.type(input, 'hi{enter}')

    expect(await screen.findByText('Hello back!')).toBeInTheDocument()
    // Regression test for T2: the stream URL must contain /api/v1 exactly
    // once. The old code built ${API_BASE}/api/v1/... while API_BASE
    // already ends in /api/v1, so the URL doubled the prefix, 404d, and
    // every run chat silently fell back to sync. The old assertion only
    // checked stringContaining, which the doubled URL also satisfied.
    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/v1/workspaces/ws-1/agents/agent-1/runs',
      expect.objectContaining({ method: 'POST' }),
    )
    expect(fetchMock.mock.calls[0][0]).not.toContain('/api/v1/api/v1')
    vi.unstubAllGlobals()
  })

  it('reconciles the bubble with run_completed output, not just the streamed deltas', async () => {
    // A lost or truncated delta must not leave a short reply: the
    // run's final output is authoritative, so the bubble ends up
    // showing it even when the streamed text says something else.
    const sse = [
      'event: RunStarted\ndata: {"type":"run_started","run_id":"run-9","session_id":"sess-9"}\n\n',
      'event: ModelDelta\ndata: {"type":"model_delta","content":"Hello "}\n\n',
      'event: ModelDelta\ndata: {"type":"model_delta","content":"back!"}\n\n',
      'event: RunCompleted\ndata: {"type":"run_completed","run_id":"run-9","session_id":"sess-9","status":"completed","output":"Hello world, this is the final text."}\n\n',
    ].join('')
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(sse))
        controller.close()
      },
    })
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, body: stream })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    const input = await screen.findByPlaceholderText('Type a message...')
    await user.type(input, 'hi{enter}')

    expect(await screen.findByText('Hello world, this is the final text.')).toBeInTheDocument()
    expect(screen.queryByText('Hello back!')).not.toBeInTheDocument()
    vi.unstubAllGlobals()
  })

  it('contains chat scroll so the page behind does not scroll', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ provider: 'openai', default_model: 'gpt-4o-mini', is_configured: true }],
    })
    renderChat()
    const messages = await screen.findByTestId('chat-messages')
    expect(messages.className).toContain('overscroll-contain')
    expect(messages.className).toContain('touch-pan-y')
  })
})

describe('ChatInterface receipt (#431)', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A' },
    })
    vi.clearAllMocks()
    queryClient.clear()
    window.localStorage.clear()
  })

  it('streamed run shows a receipt with no onRunEvent and invalidates spend', async () => {
    const sse = [
      'event: RunStarted\ndata: {"type":"run_started","run_id":"12345678-aaaa","session_id":"sess-9"}\n\n',
      'event: ModelDelta\ndata: {"type":"model_delta","content":"Hello back!"}\n\n',
      'event: RunCompleted\ndata: {"type":"run_completed","run_id":"12345678-aaaa","session_id":"sess-9","status":"completed","output":"Hello back!","usage":{"prompt_tokens":700,"completion_tokens":129,"total_tokens":829,"cost_usd":0.000412,"duration_ms":2400}}\n\n',
    ].join('')
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(sse))
        controller.close()
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, body: stream }))
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await user.type(await screen.findByPlaceholderText('Type a message...'), 'hi{enter}')
    const receipt = await screen.findByTestId('chat-receipt')
    expect(receipt.textContent).toBe('Receipt · 2.4 s · 829 tokens · $0.000412 · run 12345678')
    expect(receipt).toHaveAttribute('title', 'Run 12345678-aaaa')
    const invalidated = invalidate.mock.calls.map((c) => (c[0] as any)?.queryKey)
    expect(invalidated).toContainEqual(['budget', 'ws-1'])
    expect(invalidated).toContainEqual(['budget-breakdown', 'ws-1'])
    expect(invalidated).toContainEqual(['dashboard-stats'])
    invalidate.mockRestore()
    vi.unstubAllGlobals()
  })

  it('sync fallback run shows a receipt too', async () => {
    ;(api.post as any).mockResolvedValue({
      data: {
        run_id: 'abcdef12-3456', session_id: 'sess-1', status: 'completed',
        output: 'Ran it!', duration_ms: 850,
        usage: { prompt_tokens: 5, completion_tokens: 3, total_tokens: 8, cost_usd: 0.02, duration_ms: 850 },
      },
    })
    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await user.type(await screen.findByPlaceholderText('Type a message...'), 'do it{enter}')
    const receipt = await screen.findByTestId('chat-receipt')
    expect(receipt.textContent).toBe('Receipt · 850 ms · 8 tokens · $0.02 · run abcdef12')
  })
  it('receipt links to its trace, Retry resends, and history survives a reload (#533)', async () => {
    ;(api.post as any).mockResolvedValue({
      data: {
        run_id: 'abcdef12-3456', session_id: 'sess-1', status: 'completed',
        output: 'Ran it!', duration_ms: 850,
        usage: { prompt_tokens: 5, completion_tokens: 3, total_tokens: 8, cost_usd: 0.02, duration_ms: 850 },
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, body: null }))
    const user = userEvent.setup()
    const first = render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await user.type(await screen.findByPlaceholderText('Type a message...'), 'do it{enter}')
    expect(await screen.findByTestId('chat-receipt')).toBeInTheDocument()
    const trace = screen.getByTestId('chat-view-trace')
    expect(trace).toHaveAttribute('href', '/graphs?execution=abcdef12-3456')
    expect(trace).toHaveTextContent('View trace')
    // Retry resends the last user message as a new run.
    await user.click(screen.getByTestId('chat-retry'))
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2))
    expect((api.post as any).mock.calls[1][1]).toMatchObject({ input: 'do it' })
    await waitFor(() => expect(screen.getAllByTestId('chat-receipt')).toHaveLength(2))
    // Reload: a fresh mount for the same workspace and agent
    // restores the transcript instead of the welcome message.
    first.unmount()
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(await screen.findAllByText('Ran it!')).toHaveLength(2)
    expect(screen.getAllByText('do it')).toHaveLength(2)
    expect(screen.queryByText(/hello! i'm an ai assistant/i)).not.toBeInTheDocument()
    vi.unstubAllGlobals()
  })

  it('a paused agent reads Paused, not green Ready (#441)', async () => {
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId="agent-1" agentStatus="paused" showProviderSelector={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByText('Paused')).toBeInTheDocument()
    expect(screen.queryByText('Ready')).not.toBeInTheDocument()
  })
})

describe('ChatInterface draft and stop (#451)', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A' },
    })
    vi.clearAllMocks()
    queryClient.clear()
    window.localStorage.clear()
  })

  function renderAgentChat(agentId = 'agent-1', onRunEvent?: (event: any) => void) {
    return render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <ChatInterface title="Agent Chat" placeholder="Type a message..." workspaceId="ws-1" agentId={agentId} showProviderSelector={false} onRunEvent={onRunEvent} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  }

  it('restores the draft per workspace and target, and clears it on send and clearChat', async () => {
    ;(api.post as any).mockResolvedValue({
      data: { run_id: 'run-1', session_id: 'sess-1', status: 'completed', output: 'Ran it!' },
    })
    const user = userEvent.setup()
    const first = renderAgentChat('agent-1')
    await user.type(await screen.findByPlaceholderText('Type a message...'), 'half typed thought')
    first.unmount()

    // Reload / tab switch back: the draft is restored for this agent.
    const second = renderAgentChat('agent-1')
    expect(await screen.findByDisplayValue('half typed thought')).toBeInTheDocument()
    second.unmount()

    // A different agent in the same workspace has its own empty box.
    const other = renderAgentChat('agent-2')
    const otherInput = await screen.findByPlaceholderText('Type a message...')
    expect(otherInput).toHaveValue('')
    other.unmount()

    // Sending clears the stored draft.
    const third = renderAgentChat('agent-1')
    const input = await screen.findByDisplayValue('half typed thought')
    await user.type(input, '{enter}')
    expect(await screen.findByText('Ran it!')).toBeInTheDocument()
    expect(input).toHaveValue('')
    third.unmount()
    const fourth = renderAgentChat('agent-1')
    expect(await screen.findByPlaceholderText('Type a message...')).toHaveValue('')

    // clearChat clears the draft too.
    await user.type(screen.getByPlaceholderText('Type a message...'), 'another draft')
    await user.click(screen.getByTitle('Clear chat'))
    expect(screen.getByPlaceholderText('Type a message...')).toHaveValue('')
    fourth.unmount()
    renderAgentChat('agent-1')
    expect(await screen.findByPlaceholderText('Type a message...')).toHaveValue('')
  })

  function hangingStreamFetch(firstDelta: string | null) {
    // First call streams one delta (or none) then hangs until the
    // abort signal errors the reader, like a real fetch. Later calls
    // answer a completed reply, for the Retry.
    let calls = 0
    return vi.fn((_url: string, init: any) => {
      calls += 1
      if (calls > 1) {
        const sse = [
          'event: RunStarted\ndata: {"type":"run_started","run_id":"run-2","session_id":"sess-9"}\n\n',
          'event: ModelDelta\ndata: {"type":"model_delta","content":"Full reply"}\n\n',
          'event: RunCompleted\ndata: {"type":"run_completed","run_id":"run-2","session_id":"sess-9","status":"completed","output":"Full reply"}\n\n',
        ].join('')
        return Promise.resolve({
          ok: true,
          body: new ReadableStream({
            start(controller) {
              controller.enqueue(new TextEncoder().encode(sse))
              controller.close()
            },
          }),
        })
      }
      const body = new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(
            'event: RunStarted\ndata: {"type":"run_started","run_id":"run-9","session_id":"sess-9"}\n\n',
          ))
          if (firstDelta) {
            controller.enqueue(new TextEncoder().encode(
              `event: ModelDelta\ndata: {"type":"model_delta","content":${JSON.stringify(firstDelta)}}\n\n`,
            ))
          }
          init.signal.addEventListener('abort', () => {
            controller.error(new DOMException('aborted', 'AbortError'))
          })
        },
      })
      return Promise.resolve({ ok: true, body })
    })
  }

  it('stop mid-stream keeps the partial reply with Stopped, copy, and Retry', async () => {
    const fetchMock = hangingStreamFetch('Partial ans')
    vi.stubGlobal('fetch', fetchMock)
    ;(api.post as any).mockResolvedValue({ data: {} })
    const user = userEvent.setup()
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined)
    renderAgentChat()
    await user.type(await screen.findByPlaceholderText('Type a message...'), 'write a lot{enter}')
    expect(await screen.findByText(/Partial ans/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /stop generating/i }))
    expect(await screen.findByTestId('chat-stopped-label')).toHaveTextContent('Stopped')
    expect(screen.getByText(/Partial ans/)).toBeInTheDocument()

    // Copy still works on the partial reply.
    await user.click(screen.getByTitle('Copy message'))
    expect(writeText).toHaveBeenCalledWith('Partial ans')

    // Retry resends the last user message.
    await user.click(screen.getByTestId('chat-retry'))
    expect(await screen.findByText('Full reply')).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(JSON.parse(fetchMock.mock.calls[1][1].body).input).toBe('write a lot')
    vi.unstubAllGlobals()
  })

  it('stop reports the run cancelled so the inspector leaves Running', async () => {
    // Regression (#462): Stop aborted the stream and posted the
    // cancel but sent no terminal run event, and the reconcile poll
    // skips aborted streams, so the Playground run inspector stayed
    // on Running while the bubble said Stopped.
    const fetchMock = hangingStreamFetch('Partial ans')
    vi.stubGlobal('fetch', fetchMock)
    // A running run is flagged, not ended at once: the cancel answer
    // still says running, and the stop must still read cancelled.
    ;(api.post as any).mockResolvedValue({ data: { status: 'running' } })
    const events: any[] = []
    const user = userEvent.setup()
    renderAgentChat('agent-1', (ev) => events.push(ev))
    await user.type(await screen.findByPlaceholderText('Type a message...'), 'write a lot{enter}')
    expect(await screen.findByText(/Partial ans/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /stop generating/i }))
    expect(await screen.findByTestId('chat-stopped-label')).toHaveTextContent('Stopped')
    await waitFor(() => expect(events).toContainEqual(
      expect.objectContaining({ type: 'run_failed', run_id: 'run-9', status: 'cancelled' }),
    ))
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws-1/agents/agent-1/runs/run-9/cancel',
    )
    vi.unstubAllGlobals()
  })

  it('stop after the run already finished keeps it completed', async () => {
    // The cancel answers 400 for an ended run: re-read the stored
    // run and report its real terminal status, never cancelled.
    const fetchMock = hangingStreamFetch('Partial ans')
    vi.stubGlobal('fetch', fetchMock)
    ;(api.post as any).mockRejectedValue(new Error('Run is already completed'))
    ;(api.get as any).mockResolvedValue({
      data: { status: 'completed', output: 'Partial ans and the rest' },
    })
    const events: any[] = []
    const user = userEvent.setup()
    renderAgentChat('agent-1', (ev) => events.push(ev))
    await user.type(await screen.findByPlaceholderText('Type a message...'), 'write a lot{enter}')
    expect(await screen.findByText(/Partial ans/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /stop generating/i }))
    await waitFor(() => expect(events).toContainEqual(
      expect.objectContaining({ type: 'run_completed', run_id: 'run-9', status: 'completed' }),
    ))
    expect(events).not.toContainEqual(
      expect.objectContaining({ status: 'cancelled' }),
    )
    vi.unstubAllGlobals()
  })

  it('stop before the first token keeps a Stopped bubble with Retry', async () => {
    const fetchMock = hangingStreamFetch(null)
    vi.stubGlobal('fetch', fetchMock)
    ;(api.post as any).mockResolvedValue({ data: {} })
    const user = userEvent.setup()
    renderAgentChat()
    await user.type(await screen.findByPlaceholderText('Type a message...'), 'hello there{enter}')
    await user.click(await screen.findByRole('button', { name: /stop generating/i }))
    expect(await screen.findByTestId('chat-stopped-label')).toHaveTextContent('Stopped')
    expect(screen.getByTestId('chat-retry')).toBeInTheDocument()
    await user.click(screen.getByTestId('chat-retry'))
    expect(await screen.findByText('Full reply')).toBeInTheDocument()
    vi.unstubAllGlobals()
  })
})
