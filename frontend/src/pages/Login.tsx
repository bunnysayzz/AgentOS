import { useState, useEffect, useRef } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { EyeIcon, EyeOffIcon, LockIcon, LogInIcon, MailIcon, GoogleIcon } from '@/components/Icons'
import { apiErrorMessage, errorCode, errorMessage } from '@/types/api'
import { AuthLoading } from '@/components/AuthLayout'
import AuthCard from './AuthCard'
import { useAuthStore } from '@/stores/authStore'
import { fetchSetupStatus } from '@/services/demo'
import { fetchSsoConfig, ssoLoginUrl, type SsoConfig } from '@/services/sso'
import { submitTwoFactorChallenge } from '@/services/twoFactor'
import TwoFactorSetup from '@/components/TwoFactorSetup'
import { loginWithGoogle, checkGoogleRedirect, loginWithFirebaseEmail, firebaseUserToStoreUser, getCurrentFirebaseUser, hasGoogleRedirectFlag, type FirebaseUser } from '@/services/firebase'
import { getApiBaseUrl } from '@/utils/runtimeEnv'
import { safeRedirectPath } from '@/utils/safeRedirect'
import axios from 'axios'

const API_BASE = getApiBaseUrl()

/** First-run hint: when setup is still available, the operator (not a
    regular user) needs /setup first. Shown only then. Plain fetch, no
    react-query: this page renders in tests without a QueryClient. */
function SetupHint() {
  const [available, setAvailable] = useState(false)
  useEffect(() => {
    let cancelled = false
    fetchSetupStatus()
      .then((s) => {
        if (!cancelled) setAvailable(Boolean(s?.setup_available))
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])
  if (!available) return null
  return (
    <p className="text-center text-xs text-surface-500">
      First run?{' '}
      <Link to="/setup" className="text-primary-400 hover:text-primary-300 font-medium transition-colors">
        Set up this instance
      </Link>
    </p>
  )
}

function firebaseAuthErrorMessage(err: unknown): string {
  const code: string = errorCode(err)
  if (code.includes('user-not-found') || code.includes('wrong-password') || code.includes('invalid-credential')) {
    return 'Invalid email or password.'
  }
  if (code.includes('too-many-requests')) return 'Too many attempts. Please try again later.'
  if (code.includes('invalid-email')) return 'Please enter a valid email address.'
  if (code.includes('user-disabled')) return 'This account has been disabled.'
  return apiErrorMessage(err, 'Login failed. Please try again.')
}

function googleAuthErrorMessage(err: unknown): string {
  const record = (typeof err === 'object' && err !== null ? err : {}) as { code?: unknown; message?: unknown }
  const code = typeof record.code === 'string' ? record.code : ''
  if (code.includes('unauthorized-domain')) {
    // Console step only the app owner can do (Firebase Auth → Authorized
    // domains). The raw SDK text ("Firebase: Error
    // (auth/unauthorized-domain).") tells the user nothing actionable,
    // so say what happened and what still works.
    return 'Google sign-in is not set up for this domain yet. Use email and password below, or ask the app owner to authorize this domain in Firebase.'
  }
  if (code.includes('popup-blocked')) return 'The sign-in popup was blocked. Allow popups for this site and try again, or use email and password below.'
  return typeof record.message === 'string' ? record.message : 'Google Sign-In failed.'
}

// Google sign-in hang guard: the popup flow can legitimately take a
// while (account chooser, consent), so the last-resort guard waits 2
// minutes, not 15s, and re-checks every 30s while the popup may still
// be open instead of reporting a false timeout.
const GOOGLE_HANG_GUARD_MS = 120_000
const GOOGLE_HANG_GUARD_RECHECK_MS = 30_000

export default function Login() {
  // No document.title write here: the shared route-title map owns
  // titles (Layout for signed-in routes, the app shell for public
  // ones like this). A second writer here raced the first.

  const navigate = useNavigate()
  const setAuth = useAuthStore((s) => s.setAuth)
  const [form, setForm] = useState({ email: '', password: '' })
  const [showPassword, setShowPassword] = useState(false)
  const [loading, setLoading] = useState(false)
  // Bug 17: the form used to wait behind the "Signing you in…" spinner
  // while the redirect check ran (up to 8s on a slow IndexedDB), so a
  // plain /login visit looked like a blank black page for ~10s. Only a
  // real redirect return blocks the form now: on a plain load the form
  // renders at once and the check runs in the background instead.
  const [googleLoading, setGoogleLoading] = useState(() => hasGoogleRedirectFlag())
  // The Google popup runs with the form still visible: the whole page
  // used to hide behind the black "Signing you in…" spinner while the
  // popup promise settled, so closing the popup without signing in left
  // a stuck black screen for ~8s. Only the Google button shows a
  // waiting state now; closing the popup returns to the form at once
  // because the form never left.
  const [googlePopupBusy, setGooglePopupBusy] = useState(false)
  const [error, setError] = useState('')
  const [searchParams] = useSearchParams()

  // SSO (generic OIDC): shown when the instance configured a provider.
  const [ssoConfig, setSsoConfig] = useState<SsoConfig | null>(null)
  const [ssoLoading, setSsoLoading] = useState(false)
  useEffect(() => {
    let cancelled = false
    fetchSsoConfig()
      .then((c) => {
        if (!cancelled) setSsoConfig(c)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])

  // Second-factor step: set when a login needs a TOTP code (or 2FA
  // enrolment, when the instance requires it and the account has none).
  const [challenge, setChallenge] = useState<{ token: string; setupRequired: boolean } | null>(null)
  const [challengeCode, setChallengeCode] = useState('')
  const [useBackupCode, setUseBackupCode] = useState(false)
  const [challengeError, setChallengeError] = useState('')
  const [challengeBusy, setChallengeBusy] = useState(false)

  // Returning from the SSO provider: ?sso_code= (one-time code,
  // traded over POST; session tokens never ride in the URL) or
  // ?sso_error= (provider refused the login).
  useEffect(() => {
    const ssoCode = searchParams.get('sso_code')
    const ssoError = searchParams.get('sso_error')
    if (ssoCode || ssoError) {
      // Strip the params from history at once, before any await.
      window.history.replaceState(null, '', window.location.pathname)
    }
    if (ssoError) {
      setError(ssoError)
      setGoogleLoading(false)
      return
    }
    if (!ssoCode) return
    setSsoLoading(true)
    axios
      .post(`${API_BASE}/auth/sso/exchange`, { code: ssoCode })
      .then(({ data }) => {
        if (data.two_factor) {
          setChallenge({
            token: data.challenge_token,
            setupRequired: Boolean(data.setup_required),
          })
          return
        }
        const u = data.user
        setAuth(data.access_token, data.refresh_token ?? '', {
          id: u.id, email: u.email, username: u.username,
          fullName: u.full_name, avatarUrl: u.avatar_url, isSuperuser: u.is_superuser, isVerified: u.is_verified,
        })
        navigate(safeRedirectPath(data.next) ?? safeRedirect ?? '/dashboard', { replace: true })
      })
      .catch(() => {
        setError('The SSO sign-in did not complete. Please try again.')
      })
      .finally(() => {
        setSsoLoading(false)
        setGoogleLoading(false)
      })
    // Only on mount: the code is single-use and consumed once.
  }, [])

  // Deployment posture: local email/password auth is available on
  // Firebase-less installs (or first-admin mode); Google sign-in only
  // when a Firebase project is configured. Until the status loads, keep
  // the Firebase behaviour (the previous default).
  // Tri-state: 'loading' until setup-status answers, 'error' when it
  // never does. Create account only shows once registration is known
  // open; before that (and on error) an invite-only instance must not
  // flash a signup link that then 403s.
  const [setupState, setSetupState] = useState<
    | { kind: 'loading' }
    | { kind: 'error' }
    | { kind: 'ready'; status: import('@/services/demo').SetupStatus }
  >({ kind: 'loading' })
  const setupStatus = setupState.kind === 'ready' ? setupState.status : null
  useEffect(() => {
    let cancelled = false
    fetchSetupStatus()
      .then((s) => {
        if (!cancelled) setSetupState({ kind: 'ready', status: s })
      })
      .catch(() => {
        if (!cancelled) setSetupState({ kind: 'error' })
      })
    return () => {
      cancelled = true
    }
  }, [])
  const localAuth = setupStatus?.local_auth_available === true
  const firebaseOn = setupStatus ? setupStatus.firebase_configured : true
  const useLocalAuth = localAuth && !firebaseOn

  // Where a guest was headed when the login-only guard redirected them here
  // (e.g. /login?next=%2Fsecrets&reason=Secrets+need+an+account). Only
  // internal paths are accepted. `redirect` is the older param name, kept
  // for back-compat (Gallery links to /login?redirect=/gallery).
  const rawRedirect = searchParams.get('next') ?? searchParams.get('redirect')
  const safeRedirect = safeRedirectPath(rawRedirect)
  const reason = searchParams.get('reason') ?? ''

  // Complete authentication instantly from the Firebase ID token - no waiting
  // on a backend round-trip. The full Firestore profile (id, username,
  // superuser flag) refreshes in the background once it arrives. Unverified
  // email accounts are routed to the verification screen first; otherwise the
  // user lands back on the page they were headed to (or the dashboard).
  // First, the backend exchange checks two-factor auth: when the account
  // has TOTP on (or the instance requires 2FA and the account has none),
  // it answers 401 with a challenge instead of the profile, and the
  // login page shows the code form (or the setup flow) instead.
  const finishAuth = async (idToken: string, user: FirebaseUser) => {
    try {
      await axios.post(`${API_BASE}/auth/firebase`, { id_token: idToken })
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
      if (detail && typeof detail === 'object' && (detail as { code?: string }).code === 'two_factor_required') {
        setChallenge({
          token: (detail as { challenge_token: string }).challenge_token,
          setupRequired: Boolean((detail as { setup_required?: boolean }).setup_required),
        })
        setGoogleLoading(false)
        return
      }
      // Any other exchange failure is not fatal: the profile fetch below
      // still authenticates via the token (non-2FA accounts).
    }
    setAuth(idToken, '', firebaseUserToStoreUser(user))
    const dest = user.emailVerified === false ? '/verify-email' : (safeRedirect ?? '/dashboard')
    navigate(dest, { replace: true })

    // Background: fetch the full profile from the backend (auto-creates the
    // Firestore user on first sign-in). Apply only if still signed in.
    try {
      const { data: u } = await axios.get(`${API_BASE}/auth/me`, {
        headers: { Authorization: `Bearer ${idToken}` },
      })
      const state = useAuthStore.getState()
      if (state.accessToken === idToken) {
        state.setUser({
          id: u.id, email: u.email, username: u.username,
          fullName: u.full_name, avatarUrl: u.avatar_url, isSuperuser: u.is_superuser, isVerified: u.is_verified,
        })
      }
    } catch {
      // Optimistic profile stays - backend calls still authenticate via token.
    }
  }

  // On mount: check if we're returning from a Google redirect
  useEffect(() => {
    const cleanup = checkGoogleRedirect(
      // onSuccess: redirect completed → resolve profile via our backend
      async (user, idToken) => {
        await finishAuth(idToken, user)
      },
      // onNoRedirect: normal page load, just show the form
      () => { setGoogleLoading(false) },
      // onTimeout: the return trip never completed (Safari ITP blocks the
      // cross-site sign-in exchange). Restore the form AND explain what
      // happened, so the user is never silently stuck on the spinner.
      () => {
        setGoogleLoading(false)
        setError('Google sign-in didn\u2019t complete. Your browser may be blocking the sign-in window. Use email & password below, or try Chrome, Firefox or Edge.')
      },
    )
    return cleanup
  }, [])

  // Bug 14: in some browsers the Google popup opens as a separate tab
  // and the popup↔page handshake never resolves, even though the session
  // lands in storage. Once a Google attempt has started, every return of
  // focus to this tab re-checks the real auth state: the popup tab
  // closing is what returns focus, so a completed sign-in lands on the
  // dashboard instead of sitting behind a false timeout error.
  const googleAttemptedRef = useRef(false)
  useEffect(() => {
    const recheckSignedIn = () => {
      if (!googleAttemptedRef.current) return
      if (useAuthStore.getState().isAuthenticated) return
      void getCurrentFirebaseUser().then((current) => {
        if (!current || useAuthStore.getState().isAuthenticated) return
        void finishAuth(current.idToken, current.user)
      })
    }
    window.addEventListener('focus', recheckSignedIn)
    document.addEventListener('visibilitychange', recheckSignedIn)
    return () => {
      window.removeEventListener('focus', recheckSignedIn)
      document.removeEventListener('visibilitychange', recheckSignedIn)
    }
  }, [])

  const handleGoogleLogin = async () => {
    setError('')
    setGooglePopupBusy(true)
    googleAttemptedRef.current = true
    // Last-resort guard: if the popup/redirect flow hangs (Safari storage
    // blocked, in-app browser, slow cold start), never leave the user stuck
    // on the full-screen spinner - restore the form so they can retry or
    // use email. Cleared once the flow resolves one way or the other.
    // The guard checks the real auth state first: a hang with a completed
    // sign-in finishes the login instead of reporting a false timeout.
    // And it never reports a timeout while the Google popup may still be
    // open in front of this tab: the popup steals focus (desktop) or
    // hides this tab (separate-tab popup), so a hidden or unfocused tab
    // means the user is still looking at Google, not at a stuck page.
    // In that case the guard waits and re-checks instead of erroring.
    // Only when this tab is visible and focused again - the popup has
    // closed or the flow really stalled - does it show the timeout.
    let settled = false
    let hangGuard = setTimeout(checkHangGuard, GOOGLE_HANG_GUARD_MS)
    function checkHangGuard() {
      if (settled) return
      void getCurrentFirebaseUser().then((current) => {
        if (settled) return
        if (current) {
          settled = true
          void finishAuth(current.idToken, current.user)
          return
        }
        if (document.hidden || !document.hasFocus()) {
          hangGuard = setTimeout(checkHangGuard, GOOGLE_HANG_GUARD_RECHECK_MS)
          return
        }
        settled = true
        setGooglePopupBusy(false)
        setError('Google sign-in is taking too long. Please try again, or sign in with email below.')
      })
    }
    try {
      const result = await loginWithGoogle()
      settled = true
      clearTimeout(hangGuard)
      // Popup path: sign-in completed inline → finish auth now. A late
      // result still wins over the hang guard's error above: finishing
      // navigates away, so the stale banner never sticks.
      if (result) {
        await finishAuth(result.idToken, result.user)
        return
      }
      // Redirect path (result === null): page navigates away to Google; the
      // mount effect's checkGoogleRedirect finishes auth on return.
      // The redirect was initiated, but the browser can silently swallow the
      // navigation (popup blockers, Safari ITP, in-app browsers). If we're
      // still mounted after a moment, the user never left: restore the form
      // and let them retry - late redirect results are still consumed by
      // checkGoogleRedirect on a subsequent mount. Check the auth state
      // first: the redirect may have completed in the background.
      setTimeout(() => {
        void getCurrentFirebaseUser().then((current) => {
          if (current) {
            void finishAuth(current.idToken, current.user)
            return
          }
          setGooglePopupBusy(false)
          setError('Google sign-in didn\u2019t complete in this window. Please try again, or sign in with email below.')
        })
      }, 2000)
    } catch (err: unknown) {
      // The hang guard already restored the form with its own message;
      // a late rejection must not overwrite it with a second banner.
      if (settled) return
      settled = true
      clearTimeout(hangGuard)
      // User closing the popup is not an error - just show the form again.
      if (errorCode(err) === 'auth/popup-closed-by-user' || errorCode(err) === 'auth/user-cancelled') {
        setGooglePopupBusy(false)
        return
      }
      // Message-only SDK storage errors ("Database is closing/hidden" fired
      // while the tab is hidden) are benign - loginWithGoogle already falls
      // back to the redirect flow for them; if one escapes, treat it like a
      // cancelled popup and show the form again, not a scary banner.
      const msg = errorMessage(err)
      if (!errorCode(err) && typeof msg === 'string' && /Database is (closing|hidden)|database connection is closing/i.test(msg)) {
        setGooglePopupBusy(false)
        return
      }
      // auth/internal-error is the SDK's generic popup-plumbing failure (the
      // popup↔iframe handshake broke). loginWithGoogle handles it via the
      // redirect flow, but if one escapes (e.g. the redirect itself failed
      // mid-flight) never show the raw "Firebase: Error (auth/internal-error)."
      // text - give a clear, actionable message instead.
      if (errorCode(err) === 'auth/internal-error') {
        setGooglePopupBusy(false)
        setError('Google sign-in hit a temporary browser issue. Please try again, or use email and password below.')
        return
      }
      setError(googleAuthErrorMessage(err))
      setGooglePopupBusy(false)
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    setLoading(true)
    try {
      if (useLocalAuth) {
        // Firebase-less install: email/password against this server.
        // Local accounts are verified at creation, so straight to the
        // destination (no /verify-email step).
        const { data } = await axios.post(`${API_BASE}/auth/local/signin`, {
          email: form.email,
          password: form.password,
        })
        const u = data.user
        setAuth(data.access_token, data.refresh_token ?? '', {
          id: u.id, email: u.email, username: u.username,
          fullName: u.full_name, avatarUrl: u.avatar_url, isSuperuser: u.is_superuser, isVerified: u.is_verified,
        })
        navigate(safeRedirect ?? '/dashboard', { replace: true })
        return
      }
      const { user, idToken } = await loginWithFirebaseEmail(form.email, form.password)
      await finishAuth(idToken, user)
    } catch (err: unknown) {
      // Local sign-in with 2FA on: the backend answers 401 with a
      // challenge instead of a token - show the code form, not an error.
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
      if (detail && typeof detail === 'object' && (detail as { code?: string }).code === 'two_factor_required') {
        setChallenge({
          token: (detail as { challenge_token: string }).challenge_token,
          setupRequired: Boolean((detail as { setup_required?: boolean }).setup_required),
        })
        return
      }
      setError(useLocalAuth ? apiErrorMessage(err, 'Invalid email or password.') : firebaseAuthErrorMessage(err))
    } finally {
      setLoading(false)
    }
  }

  const handleChallengeSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!challenge) return
    setChallengeError('')
    setChallengeBusy(true)
    try {
      const result = await submitTwoFactorChallenge(challenge.token, challengeCode.trim())
      const u = result.user
      setAuth(result.access_token, result.refresh_token ?? '', {
        id: u.id, email: u.email, username: u.username,
        fullName: u.full_name ?? '', avatarUrl: u.avatar_url ?? undefined, isSuperuser: u.is_superuser, isVerified: u.is_verified,
      })
      navigate(safeRedirect ?? '/dashboard', { replace: true })
    } catch (err: unknown) {
      setChallengeError(apiErrorMessage(err, 'That code was not accepted. Try again.'))
    } finally {
      setChallengeBusy(false)
    }
  }

  // Show spinner while checking for Google redirect result
  if (googleLoading || ssoLoading) {
    return <AuthLoading message="Signing you in…" />
  }

  // Second-factor step: a code from the authenticator app (or a backup
  // code), or the setup flow when the instance requires 2FA and this
  // account has none yet.
  if (challenge) {
    if (challenge.setupRequired) {
      return (
        <AuthCard title="Set up two-factor auth" subtitle="This instance requires a second step at sign-in">
          <TwoFactorSetup
            challengeToken={challenge.token}
            onDone={(result) => {
              if (result.access_token && result.user) {
                const u = result.user
                setAuth(result.access_token, result.refresh_token ?? '', {
                  id: u.id, email: u.email, username: u.username,
                  fullName: u.full_name ?? '', avatarUrl: u.avatar_url ?? undefined, isSuperuser: u.is_superuser, isVerified: u.is_verified,
                })
                navigate(safeRedirect ?? '/dashboard', { replace: true })
              }
            }}
            onCancel={() => setChallenge(null)}
          />
        </AuthCard>
      )
    }
    return (
      <AuthCard title="Two-factor auth" subtitle="Enter the code from your authenticator app">
        <form onSubmit={handleChallengeSubmit} className="space-y-3">
          {challengeError && (
            <div data-testid="auth-error" className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
              {challengeError}
            </div>
          )}
          <div>
            <label htmlFor="challenge-code" className="block text-sm font-medium text-surface-300 mb-1.5">
              {useBackupCode ? 'Backup code' : '6-digit code'}
            </label>
            <input
              id="challenge-code"
              inputMode={useBackupCode ? 'text' : 'numeric'}
              autoComplete="one-time-code"
              placeholder={useBackupCode ? 'Backup code' : '123456'}
              value={challengeCode}
              onChange={(e) => setChallengeCode(
                useBackupCode
                  ? e.target.value.trim().slice(0, 10)
                  : e.target.value.replace(/[^0-9]/g, '').slice(0, 6),
              )}
              className="input-field w-full"
              required
            />
          </div>
          <button
            type="submit"
            disabled={challengeBusy || !challengeCode}
            className="btn-primary w-full flex items-center justify-center gap-2 disabled:opacity-50"
          >
            {challengeBusy ? 'Checking...' : 'Verify and sign in'}
          </button>
          <button
            type="button"
            onClick={() => { setUseBackupCode((v) => !v); setChallengeCode('') }}
            className="w-full text-center text-xs text-primary-400 hover:text-primary-300 font-medium"
          >
            {useBackupCode ? 'Use an authenticator code instead' : 'Lost your authenticator? Use a backup code'}
          </button>
          <button
            type="button"
            onClick={() => setChallenge(null)}
            className="w-full text-center text-xs text-surface-500 hover:text-surface-300"
          >
            Back to sign-in
          </button>
        </form>
      </AuthCard>
    )
  }

  return (
    <AuthCard>
      {/* One-line reason the guest was sent here (RequireAuth), e.g.
          "Secrets need an account" - shown above the form, not hidden. */}
      {reason && (
        <div data-testid="login-reason" className="px-4 py-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-amber-300 text-sm">
          {reason}
        </div>
      )}
      {error && (
        <div data-testid="auth-error" className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
          {error}
        </div>
      )}

      {/* Google Sign-In - popup-first. Hidden on Firebase-less installs:
          there is no Google sign-in without a Firebase project. */}
      {firebaseOn && (
      <button
        type="button"
        onClick={handleGoogleLogin}
        disabled={loading || googlePopupBusy}
        className="btn-secondary w-full"
      >
        <GoogleIcon size={18} />
        <span>{googlePopupBusy ? 'Waiting for Google…' : 'Sign in with Google'}</span>
      </button>
      )}

      {/* SSO - generic OIDC provider, shown when the instance configured one. */}
      {ssoConfig?.configured && (
      <button
        type="button"
        onClick={() => { window.location.href = ssoLoginUrl(safeRedirect) }}
        disabled={loading}
        className="btn-secondary w-full"
      >
        <LogInIcon size={18} />
        <span>Sign in with {ssoConfig.display_name}</span>
      </button>
      )}

      {firebaseOn && (
      <div className="flex items-center my-1">
        <div className="flex-grow border-t border-surface-800"></div>
        <span className="px-3 text-xs text-surface-500 uppercase tracking-wider">or continue with email</span>
        <div className="flex-grow border-t border-surface-800"></div>
      </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-3">
        <div>
          <label className="block text-sm font-medium text-surface-300 mb-1.5">Email</label>
          <div className="relative">
            <MailIcon className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-surface-500" />
            <input
              type="email"
              placeholder="you@example.com"
              value={form.email}
              onChange={(e) => setForm({ ...form, email: e.target.value })}
              className="input-field pl-10"
              required
            />
          </div>
        </div>

        <div>
          <label className="block text-sm font-medium text-surface-300 mb-1.5">Password</label>
          <div className="relative">
            <LockIcon className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-surface-500" />
            <input
              type={showPassword ? 'text' : 'password'}
              placeholder="••••••••"
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
              className="input-field pl-10 pr-10"
              required
            />
            <button
              type="button"
              onClick={() => setShowPassword(!showPassword)}
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              title={showPassword ? 'Hide password' : 'Show password'}
              className="absolute right-3.5 top-1/2 -translate-y-1/2 text-surface-500 hover:text-surface-300"
            >
              {showPassword ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
            </button>
          </div>
        </div>

        {/* Password reset is a Firebase flow - hidden on Firebase-less installs. */}
        {!useLocalAuth && (
        <div className="flex justify-end -mt-1">
          <Link
            to="/forgot-password"
            className="text-xs text-primary-400 hover:text-primary-300 font-medium transition-colors"
          >
            Forgot password?
          </Link>
        </div>
        )}

        <button
          type="submit"
          disabled={loading || googlePopupBusy}
          className="btn-primary w-full h-9 px-4 text-sm flex items-center justify-center gap-2"
        >
          {loading ? (
            <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
          ) : (
            <LogInIcon size={16} />
          )}
          {loading ? 'Signing in...' : 'Sign in'}
        </button>
      </form>

      {setupState.kind !== 'ready' ? null : setupStatus?.registration_open === false &&
        !safeRedirect?.startsWith('/invite') ? (
        <p className="text-center text-sm text-surface-400">
          Accounts are invite-only on this instance.
        </p>
      ) : (
        <p className="text-center text-sm text-surface-400">
          Don&apos;t have an account?{' '}
          <Link
            to={`/register${safeRedirect ? `?redirect=${encodeURIComponent(safeRedirect)}` : ''}`}
            className="text-primary-400 hover:text-primary-300 font-medium transition-colors"
          >
            Create account
          </Link>
        </p>
      )}

      {/* First run? The instance is not set up yet - the operator
          finishes /setup before anyone can sign in. */}
      <SetupHint />
    </AuthCard>
  )
}
