import { beforeEach, describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useSearchParams } from 'react-router-dom'
import RequireAuth from './RequireAuth'
import { useAuthStore } from '@/stores/authStore'

function RedirectProbe() {
  const [params] = useSearchParams()
  return (
    <div>
      login-page next={params.get('next')} reason={params.get('reason')}
    </div>
  )
}

function renderGated(initialPath = '/profile') {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Routes>
        <Route element={<RequireAuth />}>
          <Route path="/profile" element={<div>Profile content</div>} />
          <Route path="/api-keys" element={<div>ApiKeys content</div>} />
          <Route path="/webhook-debugger" element={<div>WebhookDebugger content</div>} />
          <Route path="/ab-testing" element={<div>ABTesting content</div>} />
          <Route path="/trash" element={<div>Trash content</div>} />
        </Route>
        <Route path="/login" element={<RedirectProbe />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('RequireAuth', () => {
  beforeEach(() => {
    localStorage.clear()
    useAuthStore.setState({
      accessToken: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
    })
  })

  it('redirects guests to /login with the intended destination and a reason', async () => {
    renderGated('/api-keys')
    // The guard must NOT render the page - it must bounce to /login and
    // remember where the guest was headed, and why.
    expect(await screen.findByText('login-page next=/api-keys reason=API keys need an account')).toBeInTheDocument()
    expect(screen.queryByText('ApiKeys content')).not.toBeInTheDocument()
  })

  it('lets authenticated users through to the page', async () => {
    useAuthStore.getState().setAuth('access', 'refresh', {
      id: 'u1', email: 'a@b.com', username: 'a', fullName: 'A',
    })
    renderGated()
    expect(await screen.findByText('Profile content')).toBeInTheDocument()
  })

  it('matches the real /webhook-debugger route, not the dead /webhooks prefix', async () => {
    renderGated('/webhook-debugger')
    expect(await screen.findByText('login-page next=/webhook-debugger reason=Webhooks need an account')).toBeInTheDocument()
    expect(screen.queryByText('WebhookDebugger content')).not.toBeInTheDocument()
  })

  it('redirects guests from /trash to sign-in with a reason, like budget and approvals (#521)', async () => {
    renderGated('/trash')
    expect(await screen.findByText('login-page next=/trash reason=Trash needs an account')).toBeInTheDocument()
    expect(screen.queryByText('Trash content')).not.toBeInTheDocument()
  })

  it('matches the real /ab-testing route, not the dead /ab-tests prefix', async () => {
    renderGated('/ab-testing')
    expect(await screen.findByText('login-page next=/ab-testing reason=A/B test config needs an account')).toBeInTheDocument()
    expect(screen.queryByText('ABTesting content')).not.toBeInTheDocument()
  })
})
