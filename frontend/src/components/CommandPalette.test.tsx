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

describe('CommandPalette ranking (#456)', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User', isSuperuser: true },
      signedInAt: Date.now(),
    })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockResolvedValue({ data: [] })
    useCommandPalette.getState().open()
  })

  async function firstResultFor(query: string) {
    const user = userEvent.setup()
    renderPalette()
    await user.type(screen.getByPlaceholderText(/search pages/i), query)
    const options = await screen.findAllByRole('option')
    expect(options.length).toBeGreaterThan(0)
    // The highlighted entry is the first option, aria-selected.
    expect(options[0]).toHaveAttribute('aria-selected', 'true')
    return options[0].textContent ?? ''
  }

  it.each([
    ['Agents', 'Agents'],
    ['backup', 'Admin'],
    ['audit', 'Admin'],
    ['starter', 'Dashboard'],
    ['logs', 'Logs'],
    ['trash', 'Trash'],
    ['ag-ui', 'API Keys'],
  ])('query %s highlights %s first', async (query, label) => {
    expect(await firstResultFor(query)).toContain(label)
  })

  it('filters workspace items and quick actions by the query', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ id: 'ws-1', name: 'Zebra Workspace', slug: 'zebra', is_personal: false }],
    })
    const user = userEvent.setup()
    renderPalette()
    expect(await screen.findByText('Zebra Workspace')).toBeInTheDocument()
    expect(screen.getByText('New agent')).toBeInTheDocument()

    await user.type(screen.getByPlaceholderText(/search pages/i), 'backup')
    expect(await screen.findByText('Admin')).toBeInTheDocument()
    expect(screen.queryByText('Zebra Workspace')).not.toBeInTheDocument()
    expect(screen.queryByText('New agent')).not.toBeInTheDocument()
  })
})
