import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import CommandPalette, { useCommandPalette } from './CommandPalette'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/demo', () => ({
  fetchSetupStatus: vi.fn(),
  fetchDemoWorkspace: vi.fn(),
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function LocationDisplay() {
  const location = useLocation()
  return <div data-testid="location">{location.pathname}{location.search}</div>
}

function renderPalette() {
  return render(
    <MemoryRouter initialEntries={['/dashboard']}>
      <QueryClientProvider client={queryClient}>
        <LocationDisplay />
        <CommandPalette />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('CommandPalette navigation entries', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
      signedInAt: Date.now(),
    })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockResolvedValue({ data: [] })
    useCommandPalette.getState().open()
  })

  it('lists the Orchestrators and Teams entries', async () => {
    renderPalette()

    expect(await screen.findByText('Orchestrators')).toBeInTheDocument()
    expect(screen.getByText('Agent Teams')).toBeInTheDocument()
  })

  it('navigates to /teams from the Teams entry', async () => {
    const user = userEvent.setup()
    renderPalette()

    await user.click(await screen.findByText('Agent Teams'))
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/teams')
    })
  })

  it('navigates to /orchestrators from the Orchestrators entry', async () => {
    const user = userEvent.setup()
    renderPalette()

    await user.click(await screen.findByText('Orchestrators'))
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/orchestrators')
    })
  })
  it('finds Approvals by pending keyword and navigates there (#426)', async () => {
    const user = userEvent.setup()
    renderPalette()
    await user.type(screen.getByPlaceholderText(/search pages/i), 'pending')
    await user.click(await screen.findByText('Approvals'))
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/approvals')
    })
  })

  it('hides Approvals for guests (#426)', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, isAuthenticated: false,
      justSignedIn: false, user: null, signedInAt: null,
    })
    renderPalette()
    expect(await screen.findByText('Dashboard')).toBeInTheDocument()
    expect(screen.queryByText('Approvals')).not.toBeInTheDocument()
  })
})
