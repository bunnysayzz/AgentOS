import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import KeysSecrets from './KeysSecrets'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchApiKeys: vi.fn(),
}))

import api from '@/services/api'
import { fetchApiKeys } from '@/services/graphql'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderPage() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <KeysSecrets />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('KeysSecrets', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchApiKeys as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation(() => Promise.resolve({ data: [] }))
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    })
  })

  it('labels the four kinds and links each to its home', async () => {
    renderPage()
    expect(await screen.findByRole('heading', { name: 'Keys & Secrets' })).toBeInTheDocument()
    expect(screen.getByText('Provider keys')).toBeInTheDocument()
    expect(screen.getByText('Workspace secrets')).toBeInTheDocument()
    expect(screen.getByText('MCP server keys')).toBeInTheDocument()
    expect(screen.getAllByText('AgentOS API keys').length).toBeGreaterThan(0)
    expect(screen.getByRole('link', { name: 'Manage providers' })).toHaveAttribute('href', '/providers')
    expect(screen.getByRole('link', { name: 'Manage secrets' })).toHaveAttribute('href', '/secrets')
    expect(screen.getByRole('link', { name: 'Manage MCP servers' })).toHaveAttribute('href', '/mcp')
    // The AgentOS API keys section is embedded, not just linked.
    await waitFor(() => expect(screen.getByText(/Manage API keys/)).toBeInTheDocument())
  })
})
