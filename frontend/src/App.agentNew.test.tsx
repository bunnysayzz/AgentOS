import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { AgentNewRoute } from './App'
import { useAuthStore } from '@/stores/authStore'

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
