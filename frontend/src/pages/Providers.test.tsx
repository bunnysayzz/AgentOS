import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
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
