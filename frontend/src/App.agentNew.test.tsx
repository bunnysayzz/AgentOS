import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AgentNewRoute } from './App'
import Agents from './pages/Agents'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
  serverLogout: vi.fn(),
  refreshSessionToken: vi.fn(),
  logoutToLogin: vi.fn(),
  getWorkflowNodeTypes: vi.fn(),
}))

vi.mock('@/services/graphql', () => ({
  fetchAgents: vi.fn(),
}))

vi.mock('@/services/demo', () => ({
  fetchSetupStatus: vi.fn(),
  fetchDemoWorkspace: vi.fn(),
}))

import api from '@/services/api'
import { fetchAgents } from '@/services/graphql'
import { fetchSetupStatus, fetchDemoWorkspace } from '@/services/demo'

function LocationDisplay() {
  const location = useLocation()
  return (
    <div data-testid="location">
      {location.pathname}
      {location.search}
    </div>
  )
}

function renderAgentNew(initialPath: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Routes>
        <Route path="/agents/new" element={<AgentNewRoute />} />
        <Route path="/workspaces/:workspaceId/agents/new" element={<AgentNewRoute />} />
        <Route
          path="/login"
          element={
            <>
              <LocationDisplay />
              <div>login-marker</div>
            </>
          }
        />
        <Route
          path="/agents"
          element={
            <>
              <LocationDisplay />
              <div>agents-list-marker</div>
            </>
          }
        />
        <Route
          path="/workspaces/:workspaceId/agents"
          element={
            <>
              <LocationDisplay />
              <div>agents-list-marker</div>
            </>
          }
        />
      </Routes>
    </MemoryRouter>,
  )
}

describe('AgentNewRoute', () => {
  it('sends guests to sign-in with the /agents/new destination preserved', async () => {
    // B5 retest: the redirect set next=/agents, losing the /agents/new
    // destination, so the user landed on the plain list after signing in.
    useAuthStore.setState({ accessToken: null, refreshToken: null, user: null, isAuthenticated: false })
    renderAgentNew('/agents/new')

    expect(await screen.findByText('login-marker')).toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('/login?next=/agents/new')
  })

  it('sends guests to sign-in with the workspace-scoped destination preserved', async () => {
    useAuthStore.setState({ accessToken: null, refreshToken: null, user: null, isAuthenticated: false })
    renderAgentNew('/workspaces/ws1/agents/new')

    expect(await screen.findByText('login-marker')).toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent(
      '/login?next=/workspaces/ws1/agents/new',
    )
  })

  it('sends signed-in users to the list with the create form open', async () => {
    useAuthStore.setState({
      accessToken: 'tok',
      refreshToken: '',
      isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.c', username: 'a', fullName: 'A' } as never,
    })
    renderAgentNew('/agents/new')

    expect(await screen.findByText('agents-list-marker')).toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('/agents?new=1')
  })
})

describe('Agent create form provider race (#520)', () => {
  it('blocks submit and hides gpt-4o until providers load and defaults apply', async () => {
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.c', username: 'a', fullName: 'A' } as never,
    })
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    ;(fetchAgents as any).mockResolvedValue([])
    ;(fetchSetupStatus as any).mockResolvedValue({})
    ;(fetchDemoWorkspace as any).mockRejectedValue({ response: { status: 403 } })
    let resolveProviders: (v: unknown) => void = () => {}
    const providersPromise = new Promise((res) => { resolveProviders = res })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/mcp/providers') return providersPromise
      if (url === '/mcp/models') return Promise.resolve({ data: { models: [] } })
      if (url === '/workspaces/') return Promise.resolve({ data: [{ id: 'ws-1', name: 'Alpha', role: 'owner' }] })
      if (url === '/workspaces/ws-1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter initialEntries={['/agents']}>
        <QueryClientProvider client={queryClient}>
          <Agents />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    fireEvent.click(await screen.findByRole('button', { name: /new agent/i }))
    fireEvent.change(await screen.findByPlaceholderText('My Agent'), { target: { value: 'Fast Agent' } })

    // While providers load: fields say so, no gpt-4o anywhere, and a
    // fast submit cannot create the agent on openai/gpt-4o.
    expect(screen.getByLabelText('Provider')).toBeDisabled()
    expect(screen.getByLabelText('Provider')).toHaveTextContent('Loading providers')
    expect(screen.getByLabelText('Model')).toBeDisabled()
    expect(screen.getByLabelText('Model')).toHaveTextContent('Loading models')
    expect(screen.queryByRole('option', { name: 'gpt-4o' })).not.toBeInTheDocument()
    const create = screen.getByRole('button', { name: /^create$/i })
    expect(create).toBeDisabled()

    resolveProviders({
      data: [{ provider: 'agentrouter', default_model: 'deepseek-v4-flash', is_configured: true, base_url: null }],
    })
    await waitFor(() => expect(create).toBeEnabled())
    expect(screen.getByLabelText('Provider')).toHaveValue('agentrouter')
    expect(screen.getByLabelText('Model')).toHaveValue('deepseek-v4-flash')
    expect(screen.queryByRole('option', { name: 'gpt-4o' })).not.toBeInTheDocument()
  })
})
