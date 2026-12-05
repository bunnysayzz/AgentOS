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

  it('shows the honest state when no demo key is configured (503)', async () => {
    const err: any = new Error('Demo chat is not configured')
    err.response = { status: 503, data: { detail: 'Demo chat is not configured: no demo provider key is set.' } }
    ;(demoChat as any).mockRejectedValue(err)
    const user = userEvent.setup()
    renderChat()

    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'hello{enter}')

    expect(await screen.findByText(/no demo provider key is set/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/login')
  })

  it('shows the caps up front (5/min, 20/hour on the shared demo)', () => {
    renderChat()
    expect(screen.getByText(/5 messages\/min, 20\/hour on the shared demo/i)).toBeInTheDocument()
  })

  it('shows a friendly message when the cap is hit (429), not the raw error', async () => {
    const err: any = new Error('Too Many Requests')
    err.response = { status: 429, data: { detail: 'Demo chat limit reached: 5 messages a minute. Wait a bit and try again.' } }
    ;(demoChat as any).mockRejectedValue(err)
    const user = userEvent.setup()
    renderChat()

    const input = screen.getByPlaceholderText('Message Support Hero…')
    await user.type(input, 'hello{enter}')

    expect(await screen.findByText(/Demo limit reached: 5 messages a minute, 20 an hour on the shared demo/i)).toBeInTheDocument()
    expect(screen.queryByText(/Demo chat limit reached/)).not.toBeInTheDocument()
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
})
