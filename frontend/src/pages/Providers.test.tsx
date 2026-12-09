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

  it('the pasted key is masked by default, like the custom form key field', () => {
    renderPage()
    const input = screen.getByPlaceholderText('Paste your API key here...') as HTMLInputElement
    expect(input.type).toBe('password')
  })

  it('the show/hide toggle reveals the key and masks it again', () => {
    renderPage()
    const input = screen.getByPlaceholderText('Paste your API key here...') as HTMLInputElement
    fireEvent.change(input, { target: { value: 'sk-secret-key' } })
    fireEvent.click(screen.getByRole('button', { name: 'Show API key' }))
    expect(input.type).toBe('text')
    expect(input.value).toBe('sk-secret-key')
    fireEvent.click(screen.getByRole('button', { name: 'Hide API key' }))
    expect(input.type).toBe('password')
  })
})

describe('Providers page: Mistral paste-key flow (bugs 3/5)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.get as any).mockResolvedValue({ data: [] })
  })

  const detectedOpenAI = {
    detected: true,
    provider: 'openai',
    label: 'OpenAI',
    base_url: 'https://api.openai.com/v1',
    default_model: 'gpt-4o-mini',
  }

  it('Mistral preset saves without auto-detect (Mistral keys have no prefix)', async () => {
    ;(api.put as any).mockResolvedValue({ data: { provider: 'mistral' } })
    ;(api.post as any).mockResolvedValue({ data: { provider: 'mistral', success: true, message: 'Connection successful' } })
    renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Mistral' }))
    fireEvent.change(screen.getByPlaceholderText('Paste your API key here...'), { target: { value: 'aB3dEf6hJk9mN2pQr5sT8uVwXyZ1aB4' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add Mistral' }))
    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith('/mcp/providers/mistral', {
        provider: 'mistral',
        api_key: 'aB3dEf6hJk9mN2pQr5sT8uVwXyZ1aB4',
        base_url: null,
        default_model: 'open-mistral-nemo',
      })
    })
    // Detect is skipped for presets: no detect call at all.
    expect(api.post).not.toHaveBeenCalledWith(
      '/mcp/providers/detect',
      expect.anything(),
    )
  })

  it('detect sends the key in the POST body, never in a URL', async () => {
    ;(api.put as any).mockResolvedValue({ data: { provider: 'openai' } })
    ;(api.post as any).mockImplementation((url: string) =>
      url === '/mcp/providers/detect'
        ? Promise.resolve({ data: detectedOpenAI })
        : Promise.resolve({ data: { provider: 'openai', success: true, message: 'Connection successful' } }),
    )
    renderPage()
    fireEvent.change(screen.getByPlaceholderText('Paste your API key here...'), { target: { value: 'sk-abc123' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add Provider' }))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/mcp/providers/detect', { api_key: 'sk-abc123' })
    })
    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith('/mcp/providers/openai', {
        provider: 'openai',
        api_key: 'sk-abc123',
        base_url: 'https://api.openai.com/v1',
        default_model: 'gpt-4o-mini',
      })
    })
    // The key never goes in a query string.
    expect((api.get as any).mock.calls.flat().join(' ')).not.toContain('/detect')
  })

  it('an undetectable key points at the presets instead of dead-ending', async () => {
    ;(api.post as any).mockResolvedValue({
      data: { detected: false, provider: null, label: 'Unknown provider', base_url: null, default_model: null },
    })
    renderPage()
    fireEvent.change(screen.getByPlaceholderText('Paste your API key here...'), { target: { value: 'aB3dEf6hJk9mN2pQr5sT8uVwXyZ1aB4' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add Provider' }))
    await waitFor(() => {
      expect(screen.getByText(/Could not identify this key\. Pick a provider below/)).toBeInTheDocument()
    })
    expect(api.put).not.toHaveBeenCalled()
  })

  it('a 403 save shows the admin/override fix inline, not a generic error', async () => {
    ;(api.put as any).mockRejectedValue({
      response: { data: { detail: 'Only admins can change instance provider keys. Ask an admin to allow user provider keys, or use a workspace provider override instead.' } },
    })
    renderPage()
    fireEvent.click(screen.getByRole('button', { name: 'Mistral' }))
    fireEvent.change(screen.getByPlaceholderText('Paste your API key here...'), { target: { value: 'aB3dEf6hJk9mN2pQr5sT8uVwXyZ1aB4' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add Mistral' }))
    await waitFor(() => {
      expect(screen.getByText(/Only admins can change instance provider keys/)).toBeInTheDocument()
    })
    expect(screen.getByText(/workspace provider override/)).toBeInTheDocument()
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
