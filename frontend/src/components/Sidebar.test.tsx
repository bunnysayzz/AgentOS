import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Sidebar from './Sidebar'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/demo', () => ({
  fetchSetupStatus: vi.fn(),
  fetchDemoWorkspace: vi.fn(),
}))

import api from '@/services/api'
import { fetchSetupStatus, fetchDemoWorkspace } from '@/services/demo'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function LocationDisplay() {
  const location = useLocation()
  return <div data-testid="location">{location.pathname}</div>
}

function renderSidebar() {
  return render(
    <MemoryRouter initialEntries={['/agents']}>
      <QueryClientProvider client={queryClient}>
        <LocationDisplay />
        <Sidebar />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Sidebar brand link', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockResolvedValue({ data: [] })
    ;(fetchSetupStatus as any).mockResolvedValue({ instance_name: 'AgentOS Studio', instance_tagline: '' })
    // Demo mode off for this test, so no demo workspace merges in.
    ;(fetchDemoWorkspace as any).mockRejectedValue({ response: { status: 403 } })
  })

  it('links the AgentOS Studio brand home and clicking it navigates to /', async () => {
    const user = userEvent.setup()
    renderSidebar()

    const brandLink = await screen.findByRole('link', { name: 'AgentOS Studio - home' })
    expect(brandLink).toHaveAttribute('href', '/')
    expect(screen.getByTestId('location')).toHaveTextContent('/agents')

    await user.click(brandLink)

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent(/^\/$/)
    })
  })
})
