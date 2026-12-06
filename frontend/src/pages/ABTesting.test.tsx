import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AxiosError } from 'axios'
import ABTesting from './ABTesting'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useToastStore } from '@/components/Toast'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchAbTests: vi.fn(),
  fetchAbTestResults: vi.fn(),
}))

import api from '@/services/api'
import { fetchAbTests } from '@/services/graphql'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderPage() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <ABTesting />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('ABTesting', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1', selectedWorkspaceName: 'Prod' })
    useToastStore.getState().clearToasts()
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchAbTests as any).mockResolvedValue([])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/prompts')) return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
  })

  it('renders the page with an empty tests state', async () => {
    renderPage()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('A/B Testing')
    expect(await screen.findByText('No A/B tests yet')).toBeInTheDocument()
  })

  it.each([
    ['string detail', 'Test not found', 'Test not found'],
    ['validation error list', [{ msg: 'Name is too long' }], undefined],
  ])('handles a create failure with %s', async (_, detail, message) => {
    const error = Object.assign(new AxiosError('Create failed'), { response: { data: { detail } } })
    vi.mocked(api.post).mockRejectedValueOnce(error)
    renderPage()

    fireEvent.click(screen.getByRole('button', { name: 'New Test' }))
    fireEvent.change(screen.getByPlaceholderText('e.g. Onboarding prompt v2'), {
      target: { value: 'Onboarding' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create Test' }))

    await waitFor(() => {
      expect(useToastStore.getState().toasts[0]).toMatchObject({
        type: 'error',
        title: 'Failed to create test',
        message,
      })
    })
  })
})
