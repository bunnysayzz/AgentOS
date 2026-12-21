import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import DemoChat from './DemoChat'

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
    )
  })

  it('shows tokens, cost and run id from the reply and notifies the host', async () => {
    ;(demoChat as any).mockResolvedValue({
      choices: [{ message: { content: 'Hello back, guest!' } }],
      run_id: '12345678-aaaa-bbbb-cccc-dddddddddddd',
      usage: { prompt_tokens: 700, completion_tokens: 129, total_tokens: 829 },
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
    expect(usage.textContent).toContain('completed')
    expect(usage.textContent).toContain('829 tokens')
    expect(usage.textContent).toContain('$0.000412')
    expect(usage.textContent).toContain('run 12345678')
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
})
