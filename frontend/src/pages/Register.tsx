import { useState, useEffect, useRef } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { EyeIcon, EyeOffIcon, LockIcon, MailIcon, UserIcon, UserPlusIcon, GoogleIcon } from '@/components/Icons'
import { apiErrorMessage, errorCode, errorMessage } from '@/types/api'
import AuthLayout, { AuthLoading } from '@/components/AuthLayout'
import axios from 'axios'
import { useAuthStore } from '@/stores/authStore'
import { fetchSetupStatus } from '@/services/demo'
import { passwordMinLength, instanceEyebrow, instanceName } from '@/utils/setupFlags'
import { loginWithGoogle, signupWithFirebaseEmail, checkGoogleRedirect, firebaseUserToStoreUser, getCurrentFirebaseUser, hasGoogleRedirectFlag, type FirebaseUser } from '@/services/firebase'
import { getApiBaseUrl } from '@/utils/runtimeEnv'
import { safeRedirectPath } from '@/utils/safeRedirect'

const API_BASE = getApiBaseUrl()

export default function Register() {
  const navigate = useNavigate()
  const setAuth = useAuthStore((s) => s.setAuth)
  const [form, setForm] = useState({ email: '', fullName: '', password: '' })
  const [showPassword, setShowPassword] = useState(false)
  const [loading, setLoading] = useState(false)
  // Bug 17: same instant-render rule as Login - only a real redirect
  // return blocks the form behind the spinner; a plain visit renders
  // the form at once while the check runs in the background.
  const [googleLoading, setGoogleLoading] = useState(() => hasGoogleRedirectFlag())
  const [error, setError] = useState('')
  const [captchaToken, setCaptchaToken] = useState('')
  const [waitlistEmail, setWaitlistEmail] = useState('')
  const [waitlistDone, setWaitlistDone] = useState('')
  const [searchParams] = useSearchParams()

  // Where a guest was headed when the login-only guard redirected them to
  // /login (which then linked here). Internal paths only.
  const rawRedirect = searchParams.get('redirect')
  const safeRedirect = safeRedirectPath(rawRedirect)
  // Arriving from a workspace invite link: the invite is the way in
  // while public registration is closed, so the closed banner would
  // be wrong and confusing here.
  const inviteRedirect = safeRedirect?.startsWith('/invite/') ?? false

  // Registration closed on this instance? The backend enforces it too
  // (401 on new users); this banner tells the user before they fill the
  // form out. The setup-nominated admin email is exempt server-side.
  // Plain fetch, no react-query: this page renders in tests without a
  // QueryClient.
  const [registrationClosed, setRegistrationClosed] = useState(false)
  const [setupStatus, setSetupStatus] = useState<import('@/services/demo').SetupStatus | null>(null)
  useEffect(() => {
    let cancelled = false
    fetchSetupStatus()
      .then((s) => {
        if (!cancelled) {
          setSetupStatus(s)
          setRegistrationClosed(s !== undefined && !s.registration_open)
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])
  // Local email/password signup is available on Firebase-less installs
  // (or first-admin mode); Google signup only with a Firebase project.
  const localAuth = setupStatus?.local_auth_available === true
  const firebaseOn = setupStatus ? setupStatus.firebase_configured : true
  const useLocalAuth = localAuth && !firebaseOn
  const turnstileSiteKey = setupStatus?.turnstile_site_key || ''
  const waitlistOpen = setupStatus?.hosted_waitlist_open === true

  // Turnstile widget for email signup on the hosted tier. Google
  // sign-in is exempt server-side (verified account). The script
  // loads only when the operator configured a site key.
  useEffect(() => {
    if (!turnstileSiteKey) return
    const w = window as unknown as {
      turnstile?: { render: (el: string, opts: Record<string, unknown>) => void }
    }
    const render = () => {
      try {
        w.turnstile?.render('#turnstile-widget', {
          sitekey: turnstileSiteKey,
          callback: (token: string) => setCaptchaToken(token),
          'expired-callback': () => setCaptchaToken(''),
        })
      } catch { /* widget already rendered */ }
    }
    if (w.turnstile) { render(); return }
    const script = document.createElement('script')
    script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js'
    script.async = true
    script.onload = render
    document.head.appendChild(script)
  }, [turnstileSiteKey])

  // Minimum password length from Admin Settings (default 8, never below
  // Firebase's 6-char floor). Shown on the field and enforced below.
  const minPasswordLength = passwordMinLength(setupStatus)

  /**
   * Exchange a Firebase ID token for the profile. The backend auto-creates
   * the Firestore user on first sign-in, so no separate register step exists.
   * Email signups land on the verification screen (their account isn't
   * verified yet); Google accounts are already verified → back to where the
   * user was headed, or the dashboard.
   */
  const finishAuth = async (idToken: string, user: FirebaseUser, dest = '/dashboard') => {
    // Navigate immediately - never block the spinner on a backend round trip
    // (the free Render instance cold-starts slowly). The Firestore user is
    // auto-created by the backend on the first authenticated call; the
    // authoritative profile is applied in the background when it responds.
    setAuth(idToken, '', firebaseUserToStoreUser(user))
    navigate(dest, { replace: true })
    try {
      const { data: u } = await axios.post(`${API_BASE}/auth/firebase`, { id_token: idToken, captcha_token: captchaToken || undefined })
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
      async (user, idToken) => {
        // Redirect-return path (popup unavailable): land back on the page
        // the guest was headed to, same as the inline popup path.
        await finishAuth(idToken, user, safeRedirect ?? '/dashboard')
      },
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

  // Bug 14 (same false timeout as Login): once a Google attempt has
  // started, every return of focus to this tab re-checks the real auth
  // state - the popup tab closing is what returns focus, so a completed
  // sign-in lands on the dashboard instead of a false timeout error.
  const googleAttemptedRef = useRef(false)
  useEffect(() => {
    const recheckSignedIn = () => {
      if (!googleAttemptedRef.current) return
      if (useAuthStore.getState().isAuthenticated) return
      void getCurrentFirebaseUser().then((current) => {
        if (!current || useAuthStore.getState().isAuthenticated) return
        void finishAuth(current.idToken, current.user, safeRedirect ?? '/dashboard')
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
    setGoogleLoading(true)
    googleAttemptedRef.current = true
    // Last-resort guard: if the popup/redirect flow hangs (Safari storage
    // blocked, in-app browser, slow cold start), never leave the user stuck
    // on the full-screen spinner - restore the form so they can retry or
    // use email. Cleared once the flow resolves one way or the other.
    // The guard checks the real auth state first: a hang with a completed
    // sign-in finishes the registration instead of reporting a false timeout.
    let settled = false
    const hangGuard = setTimeout(() => {
      if (settled) return
      settled = true
      void getCurrentFirebaseUser().then((current) => {
        if (current) {
          void finishAuth(current.idToken, current.user, safeRedirect ?? '/dashboard')
          return
        }
        setGoogleLoading(false)
        setError('Google sign-in is taking too long. Please try again, or register with email below.')
      })
    }, 15000)
    try {
      const result = await loginWithGoogle()
      settled = true
      clearTimeout(hangGuard)
      // Popup path: sign-in completed inline → finish auth now. A late
      // result still wins over the hang guard's error above: finishing
      // navigates away, so the stale banner never sticks.
      if (result) {
        await finishAuth(result.idToken, result.user, safeRedirect ?? '/dashboard')
        return
      }
      // The redirect was initiated, but the browser can silently swallow the
      // navigation (popup blockers, Safari ITP, in-app browsers). If we're
      // still mounted after a moment, the user never left: restore the form
      // and let them retry - late redirect results are still consumed by
      // checkGoogleRedirect on a subsequent mount. Check the auth state
      // first: the redirect may have completed in the background.
      setTimeout(() => {
        void getCurrentFirebaseUser().then((current) => {
          if (current) {
            void finishAuth(current.idToken, current.user, safeRedirect ?? '/dashboard')
            return
          }
          setGoogleLoading(false)
          setError('Google sign-in didn\u2019t complete in this window. Please try again, or register with email below.')
        })
      }, 6000)
    } catch (err: unknown) {
      // The hang guard already restored the form with its own message;
      // a late rejection must not overwrite it with a second banner.
      if (settled) return
      settled = true
      clearTimeout(hangGuard)
      // User closing the popup is not an error - just show the form again.
      if (errorCode(err) === 'auth/popup-closed-by-user' || errorCode(err) === 'auth/user-cancelled') {
        setGoogleLoading(false)
        return
      }
      // Benign SDK storage error fired while the tab is hidden - loginWithGoogle
      // already fell back to redirect for it; don't show a scary banner.
      const msg = errorMessage(err)
      if (!errorCode(err) && typeof msg === 'string' && /Database is (closing|hidden)|database connection is closing/i.test(msg)) {
        setGoogleLoading(false)
        return
      }
      // auth/internal-error is the SDK's generic popup-plumbing failure (the
      // popup↔iframe handshake broke). loginWithGoogle handles it via the
      // redirect flow, but if one escapes (e.g. the redirect itself failed
      // mid-flight) never show the raw "Firebase: Error (auth/internal-error)."
      // text - give a clear, actionable message instead.
      if (errorCode(err) === 'auth/internal-error') {
        setGoogleLoading(false)
        setError('Google sign-in hit a temporary browser issue. Please try again, or register with email below.')
        return
      }
      setError(apiErrorMessage(err, 'Google Sign-In failed. Please try again.'))
      setGoogleLoading(false)
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    setLoading(true)
    try {
      if (useLocalAuth) {
        // Firebase-less install: create the account on this server.
        // A plain local signup starts unverified. When email is set
        // up, the server sends a verification link and the user lands
        // on the verify page. With email off there is nothing to
        // verify with, so straight to the dashboard.
        const { data } = await axios.post(`${API_BASE}/auth/local/signup`, {
          captcha_token: captchaToken || undefined,
          email: form.email,
          password: form.password,
          full_name: form.fullName,
        })
        const u = data.user
        setAuth(data.access_token, '', {
          id: u.id, email: u.email, username: u.username,
          fullName: u.full_name, avatarUrl: u.avatar_url, isSuperuser: u.is_superuser, isVerified: u.is_verified,
        })
        const needsVerify = setupStatus?.email_enabled === true && u.is_verified === false
        navigate(needsVerify ? '/verify-email' : (safeRedirect ?? '/dashboard'), { replace: true })
        return
      }
      // Create the account in Firebase Auth (email verification is sent).
      const { user, idToken } = await signupWithFirebaseEmail(form.email, form.password)
      // Backend auto-creates the Firestore user from the verified token.
      // Redirect to the verification screen - the session is live, the
      // account just isn't verified yet.
      await finishAuth(idToken, user, '/verify-email')
    } catch (err: unknown) {
      if (useLocalAuth) {
        setError(apiErrorMessage(err, 'Registration failed. Please try again.'))
        return
      }
      const code: string = errorCode(err)
      if (code.includes('email-already-in-use')) {
        setError('An account with this email already exists. Try signing in instead.')
      } else if (code.includes('weak-password')) {
        setError(`Password is too weak. Use at least ${minPasswordLength} characters.`)
      } else {
        setError(apiErrorMessage(err, 'Registration failed. Please try again.'))
      }
    } finally {
      setLoading(false)
    }
  }

  if (googleLoading) {
    return <AuthLoading message="Signing you in…" />
  }

  return (
    <AuthLayout eyebrow={instanceEyebrow(setupStatus)} title={registrationClosed && !inviteRedirect ? 'Registration closed' : 'Create account'} subtitle={registrationClosed && !inviteRedirect ? 'Accounts are invite-only on this instance' : `Join ${instanceName(setupStatus)}`}>
          {registrationClosed && inviteRedirect && (
            <div className="px-4 py-3 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-emerald-300 text-sm">
              You have a workspace invite. Register with the email address the invite was sent to, then accept it.
            </div>
          )}
          {registrationClosed && !inviteRedirect && (
            <div className="px-4 py-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-amber-300 text-sm">
              Registration is closed on this instance. Ask the operator for an invite, or{' '}
              <Link to="/login" className="font-medium underline">sign in</Link> if you already have an account.
            </div>
          )}
          {registrationClosed && !inviteRedirect && waitlistOpen && (
            <form
              className="space-y-3"
              onSubmit={async (e) => {
                e.preventDefault()
                setError('')
                try {
                  const { data } = await axios.post(`${API_BASE}/hosted/waitlist`, { email: waitlistEmail })
                  setWaitlistDone(data.already ? 'You are already on the waitlist.' : `You are on the waitlist at position ${data.position}.`)
                } catch (err: unknown) {
                  setError(apiErrorMessage(err, 'Could not join the waitlist.'))
                }
              }}
            >
              <label className="block text-sm font-medium text-surface-300">Join the waitlist</label>
              <input type="email" placeholder="you@example.com" value={waitlistEmail}
                onChange={(e) => setWaitlistEmail(e.target.value)} className="input-field" required />
              <button type="submit" className="btn-primary w-full">Join waitlist</button>
              {waitlistDone && <p className="text-sm text-emerald-300">{waitlistDone}</p>}
            </form>
          )}
          {error && (
            <div data-testid="auth-error" className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
              {error}
            </div>
          )}

          {/* Google signup - hidden on Firebase-less installs. */}
          {firebaseOn && !(registrationClosed && !inviteRedirect) && (
          <button
            type="button"
            onClick={handleGoogleLogin}
            disabled={loading}
            className="btn-secondary w-full"
          >
            <GoogleIcon size={18} />
            <span>Sign up with Google</span>
          </button>
          )}

          {firebaseOn && !(registrationClosed && !inviteRedirect) && (
          <div className="flex items-center my-4">
            <div className="flex-grow border-t border-surface-800"></div>
            <span className="px-3 text-xs text-surface-500 uppercase tracking-wider">or register with email</span>
            <div className="flex-grow border-t border-surface-800"></div>
          </div>
          )}

          {!(registrationClosed && !inviteRedirect) && (<form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Full name</label>
              <div className="relative">
                <UserIcon className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-surface-500" />
                <input type="text" placeholder="John Doe" value={form.fullName}
                  onChange={(e) => setForm({ ...form, fullName: e.target.value })}
                  className="input-field pl-10" required />
              </div>
            </div>

            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Email</label>
              <div className="relative">
                <MailIcon className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-surface-500" />
                <input type="email" placeholder="you@example.com" value={form.email}
                  onChange={(e) => setForm({ ...form, email: e.target.value })}
                  className="input-field pl-10" required />
              </div>
            </div>

            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Password</label>
              <div className="relative">
                <LockIcon className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-surface-500" />
                <input type={showPassword ? 'text' : 'password'} placeholder="••••••••" value={form.password}
                  onChange={(e) => setForm({ ...form, password: e.target.value })}
                  className="input-field pl-10 pr-10" required minLength={minPasswordLength} />
                <p className="text-xs text-surface-500 mt-1.5">At least {minPasswordLength} characters{minPasswordLength > 6 ? ' (set by your admin)' : ''}. Firebase needs at least 6.</p>
                <button type="button" onClick={() => setShowPassword(!showPassword)}
                  className="absolute right-3.5 top-1/2 -translate-y-1/2 text-surface-500 hover:text-surface-300">
                  {showPassword ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
                </button>
              </div>
            </div>

            {turnstileSiteKey && <div id="turnstile-widget" className="flex justify-center" />}

            <button type="submit" disabled={loading}
              className="btn-primary w-full flex items-center justify-center gap-2">
              {loading ? (
                <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
              ) : (
                <UserPlusIcon size={16} />
              )}
              {loading ? 'Creating account...' : 'Create account'}
            </button>
          </form>)}

          <p className="text-center text-sm text-surface-400">
            Already have an account?{' '}
            <Link
              to={`/login${safeRedirect ? `?redirect=${encodeURIComponent(safeRedirect)}` : ''}`}
              className="text-primary-400 hover:text-primary-300 font-medium transition-colors"
            >
              Sign in
            </Link>
          </p>

          {!(registrationClosed && !inviteRedirect) && (<p className="text-center text-xs text-surface-600 pt-3 border-t border-surface-800/60">
            By creating an account, you agree to our{' '}
            <Link to="/terms" className="text-surface-500 hover:text-surface-300 transition-colors">Terms</Link>
            {' '}and{' '}
            <Link to="/privacy" className="text-surface-500 hover:text-surface-300 transition-colors">Privacy Policy</Link>
          </p>)}
    </AuthLayout>
  )
}
