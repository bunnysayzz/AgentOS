import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Providers from './Providers'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <Providers />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Providers page: one add-provider place', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.get as any).mockResolvedValue({ data: [] })
  })

  it('has one Add Provider card and no separate custom section', () => {
    renderPage()
    expect(screen.getByRole('heading', { name: 'Add Provider' })).toBeInTheDocument()
    expect(screen.queryByText('Add a custom provider')).not.toBeInTheDocument()
    // Custom fields are hidden until the Custom pill is picked.
    expect(screen.queryByLabelText(/Base URL/)).not.toBeInTheDocument()
  })

  it('picking Custom reveals the custom fields in the same card', () => {
    renderPage()
    fireEvent.click(screen.getByRole('button', { name: /^Custom$/ }))
    expect(screen.getByLabelText(/Name/)).toBeInTheDocument()
    expect(screen.getByLabelText(/Base URL/)).toBeInTheDocument()
    expect(screen.getByLabelText(/API key/)).toBeInTheDocument()
    expect(screen.getByLabelText(/Default model/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Fetch models/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Save custom provider/ })).toBeInTheDocument()
    // The quick-add key row goes away while custom is open.
    expect(screen.queryByPlaceholderText('Paste your API key here...')).not.toBeInTheDocument()
  })

  it('picking a preset hides the custom fields and keeps quick-add', () => {
    renderPage()
    fireEvent.click(screen.getByRole('button', { name: /^Custom$/ }))
    expect(screen.getByLabelText(/Base URL/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Groq' }))
    expect(screen.queryByLabelText(/Base URL/)).not.toBeInTheDocument()
    expect(screen.getByPlaceholderText('Paste your API key here...')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add Groq' })).toBeInTheDocument()
  })
})

describe('Providers page: failed provider list (bug 16)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  function mockListFailure() {
    ;(api.get as any).mockImplementation((url: string) =>
      url === '/mcp/providers'
        ? Promise.reject({ response: { data: { detail: 'Provider list failed' } } })
        : Promise.resolve({ data: [] }),
    )
  }

  it('a failed list shows the error and a retry, not "No providers configured"', async () => {
    mockListFailure()
    renderPage()
    await waitFor(() => {
      expect(screen.getByText(/Could not load providers/)).toBeInTheDocument()
    })
    expect(screen.getByText(/Provider list failed/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(screen.queryByText('No providers configured')).not.toBeInTheDocument()
  })

  it('retry re-fetches the list and shows the empty state on success', async () => {
    // The first list fetch fails, later ones succeed with no providers.
    let listCalls = 0
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/mcp/providers') {
        listCalls += 1
        if (listCalls === 1) {
          return Promise.reject({ response: { data: { detail: 'Provider list failed' } } })
        }
        return Promise.resolve({ data: [] })
      }
      return Promise.resolve({ data: [] })
    })
    renderPage()
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(screen.getByText('No providers configured')).toBeInTheDocument()
    })
    expect(screen.queryByText(/Could not load providers/)).not.toBeInTheDocument()
  })
})
