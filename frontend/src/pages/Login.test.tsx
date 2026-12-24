import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from 'react'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
// axios and firebase are mocked centrally in src/test/setup.ts
import Login from './Login'
import axios from 'axios'
import { useAuthStore } from '@/stores/authStore'
import { loginWithFirebaseEmail, loginWithGoogle, getCurrentFirebaseUser, checkGoogleRedirect, hasGoogleRedirectFlag } from '@/services/firebase'
import { fetchSsoConfig, ssoLoginUrl } from '@/services/sso'
import { submitTwoFactorChallenge } from '@/services/twoFactor'
import { fetchSetupStatus } from '@/services/demo'

vi.mock('@/services/sso', () => ({
  fetchSsoConfig: vi.fn(),
  ssoLoginUrl: vi.fn(() => 'https://idp.example.com/oauth/authorize'),
}))

vi.mock('@/services/twoFactor', () => ({
  submitTwoFactorChallenge: vi.fn(),
}))

vi.mock('@/services/demo', () => ({
  fetchSetupStatus: vi.fn(),
}))

function renderLogin() {
  return render(
    <MemoryRouter>
      <Login />
    </MemoryRouter>,
  )
}

describe('Login', () => {
  beforeEach(() => {
    localStorage.clear()
    useAuthStore.setState({
      accessToken: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
    })
    vi.clearAllMocks()
    ;(fetchSsoConfig as any).mockResolvedValue({
      enabled: false, configured: false, display_name: 'SSO', issuer_url: '',
    })
    ;(fetchSetupStatus as any).mockResolvedValue({
      setup_available: false, registration_open: true,
      local_auth_available: false, firebase_configured: true,
    })
  })

  it('renders the sign-in form', async () => {
    renderLogin()
    expect(await screen.findByPlaceholderText('you@example.com')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('••••••••')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /sign in with google/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /sign in$/i })).toBeInTheDocument()
  })

  it('is minimalist: no welcome heading, header text, or decorative copy', async () => {
    renderLogin()
    await screen.findByPlaceholderText('you@example.com')
    expect(screen.queryByText('Welcome back')).not.toBeInTheDocument()
    expect(screen.queryByText('Sign in to your account')).not.toBeInTheDocument()
    expect(screen.queryByText(/agentos studio \|/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/just exploring/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/by continuing, you agree/i)).not.toBeInTheDocument()
    expect(screen.queryByRole('heading')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'AgentOS - home' })).toHaveAttribute('href', '/')
    expect(screen.getByRole('link', { name: /forgot password/i })).toHaveAttribute('href', '/forgot-password')
    expect(await screen.findByRole('link', { name: /create account/i })).toHaveAttribute('href', '/register')
  })

  it('hides Create account when registration is closed', async () => {
    ;(fetchSetupStatus as any).mockResolvedValue({
      setup_available: false, registration_open: false,
      local_auth_available: false, firebase_configured: true,
    })
    renderLogin()
    expect(await screen.findByText(/accounts are invite-only/i)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /create account/i })).not.toBeInTheDocument()
    const signIn = screen.getByRole('button', { name: /sign in$/i })
    expect(signIn).toHaveClass('h-9')
  })

  it('hides Create account while setup-status is still loading', async () => {
    ;(fetchSetupStatus as any).mockImplementation(() => new Promise(() => {}))
    renderLogin()
    await screen.findByPlaceholderText('you@example.com')
    expect(screen.queryByRole('link', { name: /create account/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/accounts are invite-only/i)).not.toBeInTheDocument()
  })

  it('hides Create account when setup-status fails', async () => {
    ;(fetchSetupStatus as any).mockRejectedValue(new Error('down'))
    renderLogin()
    await screen.findByPlaceholderText('you@example.com')
    await act(async () => {})
    expect(screen.queryByRole('link', { name: /create account/i })).not.toBeInTheDocument()
  })

  it('logs in with Firebase email and stores the profile', async () => {
    ;(loginWithFirebaseEmail as any).mockResolvedValueOnce({
      user: { email: 'a@b.com', displayName: 'A B', photoURL: 'https://x/p.png' },
      idToken: 'firebase-id-token',
    })
    ;(axios.get as any).mockResolvedValueOnce({
      data: { id: 'u1', email: 'a@b.com', username: 'ab', full_name: 'A B', avatar_url: null, is_superuser: false },
    })

    const user = userEvent.setup()
    renderLogin()

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'a@b.com')
    await user.type(screen.getByPlaceholderText('••••••••'), 'password123')
    await user.click(screen.getByRole('button', { name: /sign in$/i }))

    await waitFor(() => expect(useAuthStore.getState().isAuthenticated).toBe(true))
    expect(useAuthStore.getState().accessToken).toBe('firebase-id-token')
    expect(useAuthStore.getState().user?.email).toBe('a@b.com')
    expect(loginWithFirebaseEmail).toHaveBeenCalledWith('a@b.com', 'password123')
    expect(axios.get).toHaveBeenCalledWith(
      `${import.meta.env.VITE_API_URL}/auth/me`,
      expect.objectContaining({ headers: { Authorization: 'Bearer firebase-id-token' } }),
    )
  })

  it('shows a friendly error on invalid credentials', async () => {
    ;(loginWithFirebaseEmail as any).mockRejectedValueOnce({
      code: 'auth/invalid-credential',
      message: 'Firebase: The supplied auth credential is incorrect.',
    })

    const user = userEvent.setup()
    renderLogin()

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'a@b.com')
    await user.type(screen.getByPlaceholderText('••••••••'), 'wrong')
    await user.click(screen.getByRole('button', { name: /sign in$/i }))

    expect(await screen.findByText('Invalid email or password.')).toBeInTheDocument()
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
  })

  it('toggles password visibility', async () => {
    const user = userEvent.setup()
    renderLogin()
    const password = await screen.findByPlaceholderText('••••••••')
    expect(password).toHaveAttribute('type', 'password')
    await user.click(screen.getByRole('button', { name: /show password/i }))
    expect(password).toHaveAttribute('type', 'text')
  })

  it('treats the benign hidden-tab storage error like a cancelled popup', async () => {
    // The Firebase SDK throws "Database is closing/hidden" (no error code)
    // when a background IndexedDB write races with the tab being hidden -
    // e.g. a sign-in popup stealing focus on desktop. It must never surface
    // as a scary error banner; the form simply shows again.
    ;(loginWithGoogle as any).mockRejectedValueOnce(new Error('Database is closing/hidden'))

    const user = userEvent.setup()
    renderLogin()

    await user.click(await screen.findByRole('button', { name: /sign in with google/i }))

    // Form comes back, no error banner, still not authenticated.
    expect(await screen.findByPlaceholderText('you@example.com')).toBeInTheDocument()
    expect(screen.queryByTestId('auth-error')).not.toBeInTheDocument()
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
  })

  it('keeps the sign-in form visible while the Google popup is open', async () => {
    // B4 retest: closing the Google popup without signing in left /login
    // on the black "Signing you in…" screen for ~8s. The form stays
    // visible while the popup is open now; only the Google button shows
    // a waiting state, so closing the popup returns to the form at once.
    let rejectPopup!: (err: unknown) => void
    ;(loginWithGoogle as any).mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectPopup = reject
        }),
    )

    const user = userEvent.setup()
    renderLogin()

    await user.click(await screen.findByRole('button', { name: /sign in with google/i }))
    // Popup still open: the form never left, no black spinner.
    expect(screen.getByPlaceholderText('you@example.com')).toBeInTheDocument()
    expect(screen.queryByText(/signing you in/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /waiting for google/i })).toBeDisabled()
    // Close the popup without signing in: the form is still there at once.
    await act(async () => {
      rejectPopup({ code: 'auth/popup-closed-by-user', message: 'Popup closed.' })
    })
    expect(screen.getByPlaceholderText('you@example.com')).toBeInTheDocument()
    expect(screen.queryByTestId('auth-error')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /sign in with google/i })).not.toBeDisabled()
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
  })

  it('shows an error banner for real Google sign-in failures', async () => {
    ;(loginWithGoogle as any).mockRejectedValueOnce({
      code: 'auth/network-request-failed',
      message: 'A network error (such as timeout, interrupted connection) has occurred.',
    })

    const user = userEvent.setup()
    renderLogin()

    await user.click(await screen.findByRole('button', { name: /sign in with google/i }))

    expect(await screen.findByTestId('auth-error')).toHaveTextContent(/network error/i)
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
  })

  it('shows a friendly message instead of the raw SDK text for auth/internal-error', async () => {
    // Safari fullscreen can surface the SDK's generic popup-plumbing error.
    // The raw "Firebase: Error (auth/internal-error)." text must never be
    // shown to users - a clear, actionable message takes its place.
    ;(loginWithGoogle as any).mockRejectedValueOnce({
      code: 'auth/internal-error',
      message: 'Firebase: Error (auth/internal-error).',
    })

    const user = userEvent.setup()
    renderLogin()

    await user.click(await screen.findByRole('button', { name: /sign in with google/i }))

    expect(await screen.findByTestId('auth-error')).toHaveTextContent(/temporary browser issue/i)
    expect(screen.queryByText(/auth\/internal-error/)).not.toBeInTheDocument()
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
  })

  it('returns to the page the guest was headed to after sign-in', async () => {
    ;(loginWithFirebaseEmail as any).mockResolvedValueOnce({
      user: { email: 'a@b.com', displayName: 'A B', photoURL: null, emailVerified: true },
      idToken: 'firebase-id-token',
    })

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/login?redirect=/profile']}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/profile" element={<div>profile-marker</div>} />
          <Route path="/dashboard" element={<div>dashboard-marker</div>} />
        </Routes>
      </MemoryRouter>,
    )

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'a@b.com')
    await user.type(screen.getByPlaceholderText('••••••••'), 'password123')
    await user.click(screen.getByRole('button', { name: /sign in$/i }))

    // Back to Settings - not the generic dashboard.
    expect(await screen.findByText('profile-marker')).toBeInTheDocument()
  })

  it('sends unverified users to the verification screen even with a redirect target', async () => {
    ;(loginWithFirebaseEmail as any).mockResolvedValueOnce({
      user: { email: 'a@b.com', displayName: 'A B', photoURL: null, emailVerified: false },
      idToken: 'firebase-id-token',
    })

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/login?redirect=/profile']}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/verify-email" element={<div>verify-marker</div>} />
          <Route path="/dashboard" element={<div>dashboard-marker</div>} />
        </Routes>
      </MemoryRouter>,
    )

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'a@b.com')
    await user.type(screen.getByPlaceholderText('••••••••'), 'password123')
    await user.click(screen.getByRole('button', { name: /sign in$/i }))

    expect(await screen.findByText('verify-marker')).toBeInTheDocument()
    expect(screen.queryByText('profile-marker')).not.toBeInTheDocument()
  })

  it('restores the form instead of hanging when the redirect flow silently fails to navigate', async () => {
    // loginWithGoogle resolves null = the same-tab redirect was initiated.
    // If the browser silently swallows the navigation (Safari ITP, popup
    // blockers, in-app browsers), the user must not be stuck on the
    // "Signing you in…" spinner forever: the safety net restores the form
    // and explains what happened.
    vi.useFakeTimers()
    try {
      ;(loginWithGoogle as any).mockResolvedValueOnce(null)
      renderLogin()

      fireEvent.click(screen.getByRole('button', { name: /sign in with google/i }))
      // React 19 no longer flushes timer-driven state updates outside act,
      // so the fake-timer advances have to run inside async act.
      await act(async () => {
        // Let loginWithGoogle resolve (sets the 6s navigation-safety timer)…
        await vi.advanceTimersByTimeAsync(0)
        // …then fire it: form restored + friendly message, no infinite spinner.
        await vi.advanceTimersByTimeAsync(6000)
      })

      expect(screen.getByPlaceholderText('you@example.com')).toBeInTheDocument()
      expect(screen.getByTestId('auth-error')).toHaveTextContent(/didn.t complete/i)
      expect(useAuthStore.getState().isAuthenticated).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('hang guard finishes the sign-in when the popup completed in the background (bug 14)', async () => {
    // The popup opened as a separate tab and its promise never resolves,
    // but the session landed in storage. The 15s hang guard must check
    // the real auth state first: a completed sign-in lands on the
    // dashboard instead of the false "taking too long" error.
    ;(loginWithGoogle as any).mockReturnValueOnce(new Promise(() => {}))
    ;(getCurrentFirebaseUser as any).mockResolvedValueOnce({
      user: { uid: 'u1', email: 'a@b.com', displayName: 'A B', photoURL: null, emailVerified: true },
      idToken: 'late-token',
    })
    render(
      <MemoryRouter initialEntries={['/login']}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/dashboard" element={<div>dashboard-marker</div>} />
        </Routes>
      </MemoryRouter>,
    )
    await screen.findByPlaceholderText('you@example.com')

    vi.useFakeTimers()
    try {
      fireEvent.click(screen.getByRole('button', { name: /sign in with google/i }))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(120000)
      })
      expect(screen.getByText('dashboard-marker')).toBeInTheDocument()
      expect(screen.queryByTestId('auth-error')).not.toBeInTheDocument()
      expect(useAuthStore.getState().isAuthenticated).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it('hang guard does not report a timeout while the Google popup is still open', async () => {
    // B3: the 15s hang guard fired while the Google popup was still open
    // at the account chooser, showing "taking too long" over a live
    // sign-in. The guard now waits 2 minutes, and while the popup is
    // in front (this tab hidden/unfocused) it re-checks instead of
    // erroring. Only once the tab is visible and focused again does
    // it report the timeout.
    ;(loginWithGoogle as any).mockReturnValueOnce(new Promise(() => {}))
    ;(getCurrentFirebaseUser as any).mockResolvedValue(null)
    const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(false)
    render(
      <MemoryRouter initialEntries={['/login']}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/dashboard" element={<div>dashboard-marker</div>} />
        </Routes>
      </MemoryRouter>,
    )
    await screen.findByPlaceholderText('you@example.com')

    vi.useFakeTimers()
    try {
      fireEvent.click(screen.getByRole('button', { name: /sign in with google/i }))
      await act(async () => {
        // 2 minutes with the popup still in front: no timeout error.
        // The form stays visible now (B4): only the Google button shows
        // a waiting state, never the black spinner.
        await vi.advanceTimersByTimeAsync(120000)
      })
      expect(screen.queryByTestId('auth-error')).not.toBeInTheDocument()
      expect(screen.getByPlaceholderText('you@example.com')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /waiting for google/i })).toBeDisabled()

      // Popup closed without completing: the tab has focus again, the
      // next re-check reports the timeout and restores the form.
      hasFocus.mockReturnValue(true)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30000)
      })
      expect(screen.getByPlaceholderText('you@example.com')).toBeInTheDocument()
      expect(screen.getByTestId('auth-error')).toHaveTextContent(/taking too long/i)
      expect(useAuthStore.getState().isAuthenticated).toBe(false)
    } finally {
      vi.useRealTimers()
      hasFocus.mockRestore()
    }
  })

  it('does not write document.title itself; the shared route-title map owns it', async () => {
    const { routeTitleLabel } = await import('@/components/Skeleton')
    expect(routeTitleLabel('/login')).toBe('Sign in')
    document.title = 'Providers · AgentOS Studio'
    renderLogin()
    await screen.findByPlaceholderText('you@example.com')
    // Unchanged here: Layout/app shell applies the shared map.
    expect(document.title).toBe('Providers · AgentOS Studio')
  })

  it('renders the form at once on a plain load, without waiting for the redirect check (bug 17)', async () => {
    // The redirect check can hang (slow/blocked IndexedDB) for up to 8s.
    // A plain /login visit must not sit behind the "Signing you in…"
    // spinner meanwhile: the form renders immediately and the check runs
    // in the background instead.
    ;(checkGoogleRedirect as any).mockImplementationOnce(() => () => {})
    renderLogin()

    expect(await screen.findByPlaceholderText('you@example.com')).toBeInTheDocument()
    expect(screen.queryByText(/signing you in/i)).not.toBeInTheDocument()
  })

  it('still blocks on the spinner when returning from a Google redirect (bug 17)', async () => {
    // A real redirect return is the one case that waits: the form stays
    // hidden until the return trip resolves, so a half-restored session
    // never flashes the form first.
    ;(hasGoogleRedirectFlag as any).mockReturnValueOnce(true)
    ;(checkGoogleRedirect as any).mockImplementationOnce(() => () => {})
    renderLogin()

    expect(screen.getByText(/signing you in/i)).toBeInTheDocument()
    expect(screen.queryByPlaceholderText('you@example.com')).not.toBeInTheDocument()
  })

  it('shows the SSO button when the instance configured a provider', async () => {
    ;(fetchSsoConfig as any).mockResolvedValue({
      enabled: true, configured: true, display_name: 'Company SSO', issuer_url: 'https://idp.example.com',
    })
    renderLogin()
    const button = await screen.findByRole('button', { name: /sign in with company sso/i })
    expect(button).toBeInTheDocument()
    fireEvent.click(button)
    expect(ssoLoginUrl).toHaveBeenCalled()
  })

  it('shows the two-factor code form when the backend asks for a second factor', async () => {
    ;(loginWithFirebaseEmail as any).mockResolvedValueOnce({
      user: { email: 'a@b.com', displayName: 'A B', photoURL: 'https://x/p.png' },
      idToken: 'firebase-id-token',
    })
    ;(axios.post as any).mockRejectedValueOnce({
      response: { data: { detail: { code: 'two_factor_required', challenge_token: 'challenge-1', setup_required: false } } },
    })
    ;(submitTwoFactorChallenge as any).mockResolvedValueOnce({
      access_token: 'local-jwt',
      user: { id: 'u1', email: 'a@b.com', username: 'ab', full_name: 'A B', avatar_url: null, is_superuser: false },
    })

    const user = userEvent.setup()
    renderLogin()

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'a@b.com')
    await user.type(screen.getByPlaceholderText('••••••••'), 'password123')
    await user.click(screen.getByRole('button', { name: /sign in$/i }))

    expect(await screen.findByText('Two-factor auth')).toBeInTheDocument()
    expect(useAuthStore.getState().isAuthenticated).toBe(false)

    await user.type(screen.getByLabelText('6-digit code'), '123456')
    await user.click(screen.getByRole('button', { name: 'Verify and sign in' }))

    await waitFor(() => expect(useAuthStore.getState().isAuthenticated).toBe(true))
    expect(useAuthStore.getState().accessToken).toBe('local-jwt')
    expect(submitTwoFactorChallenge).toHaveBeenCalledWith('challenge-1', '123456')
  })
})

