import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ModelCatalog from './ModelCatalog'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

function renderCatalog() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ModelCatalog />
    </QueryClientProvider>,
  )
}

const MODELS = {
  models: [
    { id: '1', model_name: 'gpt-4o-mini', provider: 'openai', input_price_per_1k: 0.01, output_price_per_1k: 0.02, is_active: true },
    { id: '2', model_name: 'claude-3-5-sonnet', provider: 'anthropic', input_price_per_1k: 0.03, output_price_per_1k: 0.04, is_active: true },
  ],
}
// Cost summary shape (#492): the card reads /mcp/costs, not the
// latest-50 calls list.
const CALLS = {
  summary: { total_calls: 1, total_tokens: 150, total_cost_usd: 0.5 },
}

describe('ModelCatalog counts', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows a loading state, not 0, while the counts are still loading', () => {
    ;(api.get as any).mockReturnValue(new Promise(() => {}))
    renderCatalog()
    // All four stat values wait for data instead of flashing 0.
    expect(screen.getAllByText('…')).toHaveLength(4)
    expect(screen.getByText('loading…')).toBeInTheDocument()
    expect(screen.queryByText('Total Models')).toBeInTheDocument()
    // No zero count is shown anywhere in the stat row.
    expect(screen.queryByText(/^0$/)).not.toBeInTheDocument()
  })

  it('shows the real counts once the data arrives', async () => {
    ;(api.get as any).mockImplementation((url: string) =>
      url === '/mcp/models'
        ? Promise.resolve({ data: MODELS })
        : Promise.resolve({ data: CALLS }),
    )
    renderCatalog()
    await waitFor(() => {
      expect(screen.getByText('gpt-4o-mini')).toBeInTheDocument()
    })
    expect(screen.getAllByText('2')).toHaveLength(2) // Total Models + Active
    expect(screen.getByText('1')).toBeInTheDocument() // Total Calls
    expect(screen.getByText('$0.50')).toBeInTheDocument() // Total Cost
    expect(screen.getByText('150 tokens')).toBeInTheDocument()
    expect(screen.queryByText('…')).not.toBeInTheDocument()
  })
})
