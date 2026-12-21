import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ModelCatalog from './ModelCatalog'
import McpCalls from './McpCalls'

import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderWithClient(ui: React.ReactNode) {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('ModelCatalog', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/mcp/models'))
        return Promise.resolve({
          data: { models: [{ id: 'm1', provider: 'openai', model_name: 'gpt-4o-mini', input_price_per_1k: 0.15, output_price_per_1k: 0.6, is_active: true }] },
        })
      return Promise.resolve({ data: [] })
    })
  })

  it('lists models from the catalog with prices', async () => {
    renderWithClient(<ModelCatalog />)
    expect(await screen.findByText('gpt-4o-mini', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(screen.getByText('OpenAI')).toBeInTheDocument()
    expect(screen.getByText(/\$0.15\/1K/)).toBeInTheDocument()
  }, 15_000)

  it('offers to seed when the catalog is empty', async () => {
    ;(api.get as any).mockResolvedValue({ data: [] })
    renderWithClient(<ModelCatalog />)
    expect(await screen.findByText('No models loaded', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Seed Models/ })).toBeInTheDocument()
  }, 15_000)
})

describe('McpCalls', () => {
  beforeEach(() => {
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/mcp/calls'))
        return Promise.resolve({
          data: [
            { id: 'c1', model_name: 'gpt-4o-mini', provider: 'openai', prompt_tokens: 100, completion_tokens: 50, cost_usd: 0.0001, created_at: '2026-12-06T00:00:00Z', status: 'success' },
          ],
        })
      return Promise.resolve({ data: [] })
    })
  })

  it('lists tracked calls with model, tokens and cost', async () => {
    renderWithClient(<McpCalls />)
    await screen.findByText(/150 tokens/, {}, { timeout: 10_000 })
    // Model name shows twice: the call row and the Latest Call stat.
    expect(screen.getAllByText('gpt-4o-mini')).toHaveLength(2)
    expect(screen.getByText('Success')).toBeInTheDocument()
  }, 15_000)

  it('shows the newest call in the Latest Call card, not the oldest', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/mcp/calls'))
        return Promise.resolve({
          // Newest first, as the API returns them.
          data: [
            { id: 'c3', model_name: 'deepseek-chat', provider: 'deepseek', prompt_tokens: 10, completion_tokens: 5, cost_usd: 0.0001, created_at: '2026-12-08T10:00:00Z', status: 'error' },
            { id: 'c2', model_name: 'gpt-4o', provider: 'openai', prompt_tokens: 20, completion_tokens: 10, cost_usd: 0.0002, created_at: '2026-12-07T12:00:00Z', status: 'success' },
            { id: 'c1', model_name: 'gpt-4o-mini', provider: 'openai', prompt_tokens: 100, completion_tokens: 50, cost_usd: 0.0001, created_at: '2026-12-07T00:00:00Z', status: 'success' },
          ],
        })
      return Promise.resolve({ data: [] })
    })
    queryClient.clear()
    renderWithClient(<McpCalls />)
    await screen.findByText(/15 tokens/, {}, { timeout: 10_000 })
    // Newest model + date show twice: the call row and the Latest Call card.
    expect(screen.getAllByText('deepseek-chat')).toHaveLength(2)
    expect(screen.getAllByText('2026-12-08')).toHaveLength(2)
    // Oldest date shows only in its own row, never in the card.
    expect(screen.getAllByText('2026-12-07')).toHaveLength(2)
    expect(screen.getByText('Failed')).toBeInTheDocument()
  }, 15_000)

  it('points at the Playground when there are no calls', async () => {
    ;(api.get as any).mockResolvedValue({ data: [] })
    queryClient.clear()
    renderWithClient(<McpCalls />)
    expect(await screen.findByText('No calls yet', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Open Playground/ })).toHaveAttribute('href', '/playground')
  }, 15_000)
})
