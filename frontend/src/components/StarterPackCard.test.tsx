import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import StarterPackCard from './StarterPackCard'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

import api from '@/services/api'

function renderCard() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <StarterPackCard wsId="ws-1" />
    </QueryClientProvider>,
  )
}

describe('StarterPackCard', () => {
  beforeEach(() => vi.clearAllMocks())

  it('expands to the contents the backend reports (#459)', async () => {
    ;(api.get as any).mockResolvedValue({
      data: {
        complete: false,
        contents: {
          tools: ['Weather (Open-Meteo)'],
          agents: ['Daily Helper'],
          prompts: ['Starter: Daily brief'],
          workflows: ['Morning Brief (starter)'],
        },
      },
    })
    const user = userEvent.setup()
    renderCard()
    expect(await screen.findByText(/starter pack: start with a working pack/i)).toBeInTheDocument()
    expect(screen.queryByTestId('starter-pack-contents')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /see what's inside/i }))
    const contents = screen.getByTestId('starter-pack-contents')
    expect(contents).toHaveTextContent('Weather (Open-Meteo)')
    expect(contents).toHaveTextContent('Daily Helper')
    expect(contents).toHaveTextContent('Morning Brief (starter)')
  })

  it('guest sees a preview with sign-in, and no status call (#462)', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <StarterPackCard wsId="" guest />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByText(/starter pack: start with a working pack/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /sign in to install starter pack/i })).toBeInTheDocument()
    expect(api.get).not.toHaveBeenCalled()
  })

  it('falls back to the static list when the backend sends no contents', async () => {
    ;(api.get as any).mockResolvedValue({ data: { complete: false } })
    const user = userEvent.setup()
    renderCard()
    await user.click(await screen.findByRole('button', { name: /see what's inside/i }))
    const contents = screen.getByTestId('starter-pack-contents')
    expect(contents).toHaveTextContent('QR Code (QRServer)')
    expect(contents).toHaveTextContent('Tools (8)')
    expect(contents).toHaveTextContent('Agents (6)')
    expect(contents).toHaveTextContent('Workflows (4)')
    expect(contents).toHaveTextContent('Starter Support Team')
  })
})
