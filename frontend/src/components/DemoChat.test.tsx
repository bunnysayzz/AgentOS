import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import DemoChat, { suggestionsForAgent } from './DemoChat'

vi.mock('@/services/demo', () => ({
  demoChat: vi.fn(),
}))

import { demoChat } from '@/services/demo'

const AGENT = {
  id: 'agent-1',
  name: 'Support Hero',
  description: null,
  model_provider: 'agentrouter',
  model_name: 'deepseek/deepseek-v4-flash',
}

function renderChat() {
  return render(
    <MemoryRouter>
      <DemoChat agent={AGENT} onClose={() => {}} />
    </MemoryRouter>,
  )
}

describe('DemoChat', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    document.body.style.overflow = ''
    document.body.style.overscrollBehavior = ''
  })

  it('sends a message and renders the capped demo reply', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'Hello back, guest!' } }],
    })
    const user = userEvent.setup()
    renderChat()

    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'hello{enter}')

    expect(await screen.findByText('Hello back, guest!')).toBeInTheDocument()
    expect(demoChat).toHaveBeenCalledWith(
      'agent-1',
      expect.arrayContaining([{ role: 'user', content: 'hello' }]),
      undefined,
      expect.any(AbortSignal),
      expect.any(Function),
      expect.any(Function),
    )
  })

  it('shows tokens, cost and run id from the reply and notifies the host', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'Hello back, guest!' } }],
      run_id: '12345678-aaaa-bbbb-cccc-dddddddddddd',
      usage: { prompt_tokens: 700, completion_tokens: 129, total_tokens: 829, duration_ms: 2400 },
      cost_usd: 0.000412,
    })
    const onRunComplete = vi.fn()
    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <DemoChat agent={AGENT} onClose={() => {}} onRunComplete={onRunComplete} />
      </MemoryRouter>,
    )
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'hello{enter}')
    const usage = await screen.findByTestId('demo-chat-usage')
    // Exact text (#432): substring asserts let 'completedReceipt'
    // ship with the missing space.
    expect(usage.textContent).toBe('completed Receipt · 2.4 s · 829 tokens · $0.000412 · run 12345678')
    expect(onRunComplete).toHaveBeenCalledTimes(1)
  })

  it('shows the honest state when no demo key is configured (503)', async () => {
    const err: any = new Error('Demo chat is not configured')
    err.response = { status: 503, data: { detail: 'Demo chat is unavailable: a provider is named for this demo, but it is not configured with a usable provider key on this deployment.' } }
    ;(demoChat as any).mockRejectedValue(err)
    const user = userEvent.setup()
    renderChat()

    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'hello{enter}')

    expect(await screen.findByText(/not configured with a usable provider key/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/login')
  })

  it('own-key wording branches on keyMissing and clears after a reply (#459)', async () => {
    const user = userEvent.setup()
    renderChat()
    // Voluntary own key: demo is fine, wording must not claim it is down.
    await user.click(screen.getByRole('button', { name: /use your own provider key/i }))
    expect(screen.getByText(/use it instead of the demo key/i)).toBeInTheDocument()
    expect(screen.queryByText(/demo provider is unavailable/i)).not.toBeInTheDocument()
  })

  it('503 then own key reply clears the missing-key lock', async () => {
    const err: any = new Error('Demo chat is not configured')
    err.response = { status: 503, data: { detail: 'Demo chat is unavailable: no usable provider key.' } }
    ;(demoChat as any).mockRejectedValueOnce(err).mockResolvedValue({
      choices: [{ message: { content: 'back with your key' } }],
    })
    const user = userEvent.setup()
    renderChat()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'hello{enter}')
    expect(await screen.findByText(/demo provider is unavailable/i)).toBeInTheDocument()
    // Composer stays typeable even then (#501).
    expect(screen.getByPlaceholderText('Message Support Hero…')).not.toBeDisabled()

    await user.type(
      screen.getByPlaceholderText('Your provider key, for this session only'),
      'sk-test-123',
    )
    await user.click(screen.getByRole('button', { name: /Retry/ }))
    expect(await screen.findByText('back with your key')).toBeInTheDocument()
    expect(screen.queryByText(/demo provider is unavailable/i)).not.toBeInTheDocument()
    expect(screen.getByText(/using your key for this chat/i)).toBeInTheDocument()
    expect(screen.getByPlaceholderText('Message Support Hero…')).not.toBeDisabled()
  })

  it('shows the shared limit up front without hardcoding deployment caps', () => {
    renderChat()
    expect(screen.getByText(/shared rate limit applies/i)).toBeInTheDocument()
    expect(screen.queryByText(/5 messages\/min/i)).not.toBeInTheDocument()
  })

  it('shows a friendly message when the cap is hit (429), not the raw error', async () => {
    const err: any = new Error('Too Many Requests')
    err.response = { status: 429, data: { detail: 'Demo chat limit reached: 5 messages a minute. Wait a bit and try again.' } }
    ;(demoChat as any).mockRejectedValue(err)
    const user = userEvent.setup()
    renderChat()

    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'hello{enter}')

    expect(await screen.findByText(/Demo chat limit reached: 5 messages a minute/i)).toBeInTheDocument()
  })

  it('shows remaining messages after a reply', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'Hello back, guest!' } }],
      remainingMinute: 4,
      remainingHour: 19,
    })
    const user = userEvent.setup()
    renderChat()

    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'hello{enter}')

    expect(await screen.findByText(/4 left this minute/i)).toBeInTheDocument()
  })

  it('quota header decrements after each message (#560)', async () => {
    ;(demoChat as any)
      .mockResolvedValueOnce({
        choices: [{ message: { content: 'one' } }],
        remainingMinute: 1,
        remainingHour: 9,
      })
      .mockResolvedValueOnce({
        choices: [{ message: { content: 'two' } }],
        remainingMinute: 0,
        remainingHour: 8,
      })
    const user = userEvent.setup()
    renderChat()
    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'first{enter}')
    expect(await screen.findByText(/1 left this minute · 9 left this hour/i)).toBeInTheDocument()
    await user.type(input, 'second{enter}')
    expect(await screen.findByText(/0 left this minute · 8 left this hour/i)).toBeInTheDocument()
  })

  it('suggestions match the agent, order question only for support (#560)', () => {
    const writing = suggestionsForAgent({ name: 'Writing Starter', description: 'Drafts and rewrites', try_samples: [] })
    expect(writing.join(' ')).not.toContain('ORD-1234')
    expect(writing[0]).toMatch(/launch post/i)
    const support = suggestionsForAgent({ name: 'Support Hero', description: null, try_samples: [] })
    expect(support[0]).toContain('ORD-1234')
    const seeded = suggestionsForAgent({ name: 'Writing Starter', description: null, try_samples: ['Seeded sample'] })
    expect(seeded).toEqual(['Seeded sample'])
    const generic = suggestionsForAgent({ name: 'Helper', description: null })
    expect(generic.join(' ')).not.toContain('ORD-1234')
  })

  it('writing agent chat opens with writing suggestions, not order status (#560)', () => {
    render(
      <MemoryRouter>
        <DemoChat agent={{ ...AGENT, name: 'Writing Starter' }} onClose={() => {}} />
      </MemoryRouter>,
    )
    expect(screen.getByRole('button', { name: /launch post/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /ORD-1234/ })).not.toBeInTheDocument()
  })

  it('locks body scroll and contains overscroll while open', () => {
    document.body.style.overflow = 'auto'
    const { unmount } = renderChat()
    expect(document.body.style.overflow).toBe('hidden')
    expect(document.body.style.overscrollBehavior).toBe('none')
    const panel = screen.getByTestId('demo-chat-panel')
    expect(panel.className).toContain('overscroll-contain')
    expect(panel.className).toContain('100dvh')
    const messages = screen.getByTestId('demo-chat-messages')
    expect(messages.className).toContain('overscroll-contain')
    expect(messages.className).toContain('touch-pan-y')
    unmount()
    expect(document.body.style.overflow).toBe('auto')
    expect(document.body.style.overscrollBehavior).toBe('')
  })

  it('is a right-side chat panel that expands, with focus in the composer', async () => {
    const user = userEvent.setup()
    renderChat()
    const panel = screen.getByTestId('demo-chat-panel')
    expect(panel.dataset.variant).toBe('chat')
    expect(panel.className).toContain('sm:w-[420px]')
    expect(screen.getByPlaceholderText('Message Support Hero…')).toHaveFocus()
    await user.click(screen.getByRole('button', { name: 'Expand chat panel' }))
    expect(panel.className).toContain('sm:w-[720px]')
    expect(panel.dataset.expanded).toBe('true')
    await user.click(screen.getByRole('button', { name: 'Shrink chat panel' }))
    expect(panel.className).not.toContain('sm:w-[720px]')
  })

  it('multiline composer: Shift+Enter adds a line, Enter sends', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'ok' } }],
    })
    const user = userEvent.setup()
    renderChat()
    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'line one{shift>}{enter}{/shift}line two')
    expect(input).toHaveValue('line one\nline two')
    expect(demoChat).not.toHaveBeenCalled()
    await user.type(input, '{enter}')
    expect(await screen.findByText('ok')).toBeInTheDocument()
    expect(demoChat).toHaveBeenCalledWith(
      'agent-1',
      [{ role: 'user', content: 'line one\nline two' }],
      undefined,
      expect.any(AbortSignal),
      expect.any(Function),
      expect.any(Function),
    )
  })

  it('stop aborts the request, keeps the message, and retry resends it', async () => {
    ;(demoChat as any).mockImplementation(
      (_id: string, _msgs: unknown, _key: unknown, signal: AbortSignal) =>
        new Promise((_resolve, reject) => {
          signal.addEventListener('abort', () => {
            const err: any = new Error('canceled')
            err.code = 'ERR_CANCELED'
            reject(err)
          })
        }),
    )
    const user = userEvent.setup()
    renderChat()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'hello{enter}')
    await user.click(await screen.findByRole('button', { name: 'Stop generating' }))
    expect(await screen.findByText(/Stopped\. Your message is still here\./)).toBeInTheDocument()
    expect(screen.getByText('hello')).toBeInTheDocument()

    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'second try reply' } }],
    })
    await user.click(screen.getByRole('button', { name: /Retry/ }))
    expect(await screen.findByText('second try reply')).toBeInTheDocument()
  })

  it('error keeps the typed message and retry succeeds without retyping', async () => {
    const err: any = new Error('boom')
    err.response = { status: 500, data: { detail: 'Provider exploded.' } }
    ;(demoChat as any).mockRejectedValueOnce(err).mockResolvedValue({
      choices: [{ message: { content: 'recovered' } }],
    })
    const user = userEvent.setup()
    renderChat()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'hello{enter}')
    expect(await screen.findByText('Provider exploded.')).toBeInTheDocument()
    expect(screen.getByText('hello')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /Retry/ }))
    expect(await screen.findByText('recovered')).toBeInTheDocument()
  })

  it('copies a reply and edits the last user message back into the composer', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'copy me' } }],
    })
    const writeText = vi.fn().mockResolvedValue(undefined)
    const user = userEvent.setup()
    // After setup: userEvent installs its own clipboard stub, so the
    // spy has to replace it afterwards.
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
    renderChat()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'hello{enter}')
    expect(await screen.findByText('copy me')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Copy reply' }))
    expect(writeText).toHaveBeenCalledWith('copy me')
    expect(await screen.findByText('Copied')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Edit last message' }))
    expect(screen.getByPlaceholderText('Message Support Hero…')).toHaveValue('hello')
    expect(screen.queryByText('copy me')).not.toBeInTheDocument()
  })

  it('draft is kept per agent in the tab and restored on reopen', async () => {
    const user = userEvent.setup()
    const first = renderChat()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'half typed')
    first.unmount()
    renderChat()
    expect(screen.getByPlaceholderText('Message Support Hero…')).toHaveValue('half typed')
  })

  it('suggestion chips send straight away', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'I help with support.' } }],
    })
    const user = userEvent.setup()
    renderChat()
    await user.click(screen.getByRole('button', { name: 'What can you help with?' }))
    expect(await screen.findByText('I help with support.')).toBeInTheDocument()
    expect(demoChat).toHaveBeenCalledWith(
      'agent-1',
      [{ role: 'user', content: 'What can you help with?' }],
      undefined,
      expect.any(AbortSignal),
      expect.any(Function),
      expect.any(Function),
    )
  })

  it('jump to latest appears only after scrolling away from the bottom', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'reply' } }],
    })
    const user = userEvent.setup()
    renderChat()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'hello{enter}')
    expect(await screen.findByText('reply')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Jump to latest message' })).not.toBeInTheDocument()

    const list = screen.getByTestId('demo-chat-messages')
    Object.defineProperties(list, {
      scrollHeight: { value: 1000, configurable: true },
      clientHeight: { value: 200, configurable: true },
      scrollTop: { value: 0, configurable: true, writable: true },
    })
    list.dispatchEvent(new Event('scroll', { bubbles: true }))
    expect(
      await screen.findByRole('button', { name: 'Jump to latest message' }),
    ).toBeInTheDocument()
  })

  it('streams partial text live and keeps it with a receipt on stop (#466)', async () => {
    ;(demoChat as any).mockImplementation(
      (_id: string, _msgs: unknown, _key: unknown, signal: AbortSignal, onDelta: any, onRunId: any) =>
        new Promise((_resolve, reject) => {
          onRunId('abcdef12-aaaa-bbbb-cccc-dddddddddddd')
          onDelta('Partial ans')
          signal.addEventListener('abort', () => {
            const err: any = new Error('canceled')
            err.code = 'ERR_CANCELED'
            reject(err)
          })
        }),
    )
    const user = userEvent.setup()
    renderChat()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'hello{enter}')
    expect(await screen.findByTestId('demo-chat-streaming')).toHaveTextContent('Partial ans')
    await user.click(screen.getByRole('button', { name: 'Stop generating' }))
    expect(await screen.findByText(/Stopped\. Your message is still here\./)).toBeInTheDocument()
    expect(screen.getByText('Partial ans')).toBeInTheDocument()
    expect(screen.getByTestId('demo-chat-usage').textContent).toBe('stopped Receipt · run abcdef12')
  })

  it('failed streamed run shows error plus receipt, partial kept (#466)', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'half a reply' } }],
      status: 'failed',
      error: 'Demo chat is unavailable: the configured provider did not answer.',
      run_id: '12345678-aaaa-bbbb-cccc-dddddddddddd',
      usage: { prompt_tokens: 700, completion_tokens: 129, total_tokens: 1976 },
      cost_usd: 0.00039,
    })
    const user = userEvent.setup()
    renderChat()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'hello{enter}')
    expect(await screen.findByText(/provider did not answer/i)).toBeInTheDocument()
    expect(screen.getByText('half a reply')).toBeInTheDocument()
    expect(screen.getByTestId('demo-chat-error-receipt').textContent).toBe(
      'failed Receipt · 1,976 tokens · $0.00039 · run 12345678 · View trace',
    )
  })

  it('provider 502 keeps composer usable and offers Copy on the failure (#501)', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: '' } }],
      status: 'failed',
      error: 'AgentRouter is having server issues (HTTP 502). Try again shortly.',
      run_id: '12345678-aaaa-bbbb-cccc-dddddddddddd',
      usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 },
      cost_usd: 0,
    })
    const user = userEvent.setup()
    renderChat()
    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'hello{enter}')
    expect(await screen.findByText(/HTTP 502/)).toBeInTheDocument()
    expect(screen.getByPlaceholderText('Message Support Hero…')).not.toBeDisabled()
    expect(screen.getByRole('button', { name: 'Copy error' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/ })).toBeInTheDocument()
    expect(screen.queryByText(/demo provider is unavailable/i)).not.toBeInTheDocument()
    await user.type(screen.getByPlaceholderText('Message Support Hero…'), 'again')
    expect(screen.getByPlaceholderText('Message Support Hero…')).toHaveValue('again')
  })
})
