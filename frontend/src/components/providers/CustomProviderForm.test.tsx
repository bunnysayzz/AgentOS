import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import CustomProviderForm from './CustomProviderForm'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

function renderForm() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <CustomProviderForm />
    </QueryClientProvider>,
  )
}

describe('CustomProviderForm', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders all four required fields', () => {
    renderForm()
    expect(screen.getByLabelText(/Name/)).toBeInTheDocument()
    expect(screen.getByLabelText(/Base URL/)).toBeInTheDocument()
    expect(screen.getByLabelText(/API key/)).toBeInTheDocument()
    expect(screen.getByLabelText(/Default model/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Save custom provider/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Fetch models/ })).toBeInTheDocument()
  })

  it('names the missing fields instead of failing silently', async () => {
    renderForm()
    fireEvent.click(screen.getByRole('button', { name: /Save custom provider/ }))
    await waitFor(() => {
      expect(screen.getByText(/Missing name, base URL, API key, default model/)).toBeInTheDocument()
    })
    expect(api.put).not.toHaveBeenCalled()
  })

  it('fetch models fills the model picker from the endpoint', async () => {
    ;(api.post as any).mockResolvedValue({ data: { models: ['my-model', 'my-model-2'] } })
    renderForm()
    fireEvent.change(screen.getByLabelText(/Base URL/), { target: { value: 'https://gw.example.com/v1' } })
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: 'test-key' } })
    fireEvent.click(screen.getByRole('button', { name: /Fetch models/ }))
    await waitFor(() => {
      expect(screen.getByText(/2 models found/)).toBeInTheDocument()
    })
    expect(api.post).toHaveBeenCalledWith(
      '/mcp/providers/custom/fetch-models',
      { base_url: 'https://gw.example.com/v1', api_key: 'test-key' },
    )
    // The model field becomes a select with the fetched models.
    expect(screen.getByLabelText(/Default model/) as HTMLSelectElement).toBeInTheDocument()
  })

  it('fetch models failure shows the error inline and saves nothing', async () => {
    ;(api.post as any).mockRejectedValue({
      response: { data: { detail: 'Could not reach the provider: name resolution failed' } },
    })
    renderForm()
    fireEvent.change(screen.getByLabelText(/Base URL/), { target: { value: 'https://gw.example.com/v1' } })
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: 'test-key' } })
    fireEvent.click(screen.getByRole('button', { name: /Fetch models/ }))
    await waitFor(() => {
      expect(screen.getByText(/Could not reach the provider/)).toBeInTheDocument()
    })
    expect(api.put).not.toHaveBeenCalled()
  })

  it('saves the custom provider with name, URL, key and model', async () => {
    ;(api.put as any).mockResolvedValue({ data: { provider: 'custom' } })
    ;(api.post as any).mockResolvedValue({ data: { success: true, message: 'Connection successful' } })
    renderForm()
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'My Box' } })
    fireEvent.change(screen.getByLabelText(/Base URL/), { target: { value: 'https://gw.example.com/v1' } })
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: 'test-key' } })
    fireEvent.change(screen.getByLabelText(/Default model/), { target: { value: 'my-model' } })
    fireEvent.click(screen.getByRole('button', { name: /Save custom provider/ }))
    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith('/mcp/providers/custom', {
        provider: 'custom',
        api_key: 'test-key',
        base_url: 'https://gw.example.com/v1',
        default_model: 'my-model',
        display_name: 'My Box',
      })
    })
    await waitFor(() => {
      expect(screen.getByText(/Custom provider saved/)).toBeInTheDocument()
    })
  })
})
