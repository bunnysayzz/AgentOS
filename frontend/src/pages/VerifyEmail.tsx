import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { CheckCircleIcon, MailIcon, RefreshCwIcon, AlertCircleIcon, ArrowRightIcon } from '@/components/Icons'
import { apiErrorMessage, errorCode } from '@/types/api'
import AuthLayout from '@/components/AuthLayout'
import { firebaseAuth, resendVerificationEmail, reloadFirebaseUser } from '@/services/firebase'
import { useAuthStore } from '@/stores/authStore'
import { fetchSetupStatus } from '@/services/demo'
import api from '@/services/api'

const POLL_INTERVAL_MS = 3000
const SUCCESS_PAUSE_MS = 1400

export default function VerifyEmail() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  // Emailed or admin copied link for a local account. The token is
  // redeemed by POST when the user clicks the button below, never on
  // page load, so a mail scanner prefetch cannot burn it.
  const token = searchParams.get('token') || ''
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  const storeUser = useAuthStore((s) => s.user)
  const localUnverified = !token && isAuthenticated && storeUser?.isVerified === false
  const [emailEnabled, setEmailEnabled] = useState<boolean | null>(null)
  const [redeeming, setRedeeming] = useState(false)
  const [email, setEmail] = useState('')
  const [verified, setVerified] = useState(false)
  const [sending, setSending] = useState(false)
  const [resendSent, setResendSent] = useState(false)
  const [error, setError] = useState('')
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null)

  // Resolve the initial state, then poll Firebase until the link is clicked
  // (the click lands the user back in any tab - we detect it within seconds,
  // no manual refresh needed). All timers are tracked and cleared on unmount.
  useEffect(() => {
    if (token) return
    if (localUnverified) {
      setEmail(storeUser?.email || '')
      fetchSetupStatus()
        .then((status) => setEmailEnabled(status.email_enabled === true))
        .catch(() => setEmailEnabled(null))
      return
    }
    let successTimer: ReturnType<typeof setTimeout> | null = null

    const clearTimers = () => {
      if (pollRef.current) {
        clearInterval(pollRef.current)
        pollRef.current = null
      }
      if (successTimer) {
        clearTimeout(successTimer)
        successTimer = null
      }
    }

    const startPolling = () => {
      pollRef.current = setInterval(async () => {
        // Don't hammer Firebase Auth from hidden tabs (background + other
        // open tabs) - the user can only click the link while looking at it.
        if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
        try {
          const u = await reloadFirebaseUser()
          if (u?.emailVerified) {
            setVerified(true)
            clearTimers()
            // Brief success pause, then land on the dashboard.
            successTimer = setTimeout(() => navigate('/dashboard', { replace: true }), SUCCESS_PAUSE_MS)
          }
        } catch {
          // Transient (offline, hidden tab) - keep polling on the next tick.
        }
      }, POLL_INTERVAL_MS)
    }

    const resolveSession = () => {
      const user = firebaseAuth?.currentUser
      if (!user) {
        // No Firebase session. If a backend session still exists (e.g. the
        // account was deleted in Firebase), fall through to the dashboard;
        // otherwise ask the user to sign in.
        navigate(isAuthenticated ? '/dashboard' : '/login', { replace: true })
        return
      }
      setEmail(user.email || '')
      if (user.emailVerified) {
        navigate('/dashboard', { replace: true })
        return
      }
      startPolling()
    }

    if (firebaseAuth?.currentUser) {
      resolveSession()
    } else {
      // On a direct page load the persisted session can restore asynchronously
      // - wait a short grace period before bouncing the user to /login.
      successTimer = setTimeout(resolveSession, 600)
    }

    return clearTimers
    // Run once on mount only - the redirect decision + poll loop live in the
    // closure; re-running on identity changes would restart the poll timer.
  }, [])

  const handleRedeem = async () => {
    setError('')
    setRedeeming(true)
    try {
      await api.post('/auth/email/verify/redeem', { token })
      setVerified(true)
      setTimeout(() => navigate('/login', { replace: true }), SUCCESS_PAUSE_MS)
    } catch (err: unknown) {
      setError(
        apiErrorMessage(
          err,
          'That verification link is invalid, expired, or already used.',
        ),
      )
    } finally {
      setRedeeming(false)
    }
  }

  const handleResend = async () => {
    setError('')
    setSending(true)
    setResendSent(false)
    try {
      if (localUnverified) {
        await api.post('/auth/email/verify/request')
      } else {
        await resendVerificationEmail()
      }
      setResendSent(true)
    } catch (err: unknown) {
      const code: string = errorCode(err)
      if (code.includes('too-many-requests')) {
        setError('Too many requests. Please wait a minute before resending.')
      } else {
        setError(apiErrorMessage(err, 'Could not send the verification email. Please try again.'))
      }
    } finally {
      setSending(false)
    }
  }

  return (
    <AuthLayout eyebrow="AgentOS | one last step" title={verified ? 'Email verified!' : 'Verify your email'} subtitle={verified ? 'Your account is ready. Taking you to your dashboard…' : 'We sent a verification link to your inbox.'}
      footer={(
          <div className="flex items-center justify-center gap-1.5 mt-5 text-xs text-surface-500">
            <AlertCircleIcon size={12} />
            <span>
              Want to use a different email?{' '}
              <Link to="/settings?tab=profile" className="text-primary-400 hover:text-primary-300 transition-colors">
                Manage your account
              </Link>
            </span>
          </div>
        )}>
          {verified ? (
            <div className="flex flex-col items-center py-4 space-y-3">
              <div className="w-16 h-16 rounded-full bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center">
                <CheckCircleIcon size={30} className="text-emerald-400" />
              </div>
              <p className="text-surface-300 text-sm text-center">
                {email ? (
                  <>
                    <span className="font-medium text-surface-100">{email}</span> is now verified.
                  </>
                ) : (
                  'Your email is now verified.'
                )}
              </p>
            </div>
          ) : token ? (
            <div className="space-y-4">
              <p className="text-sm text-surface-300 text-center">
                Click below to confirm this email address for your account.
                The link works once.
              </p>
              {error && (
                <div className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
                  {error}
                </div>
              )}
              <button
                type="button"
                onClick={handleRedeem}
                disabled={redeeming}
                className="btn-primary w-full flex items-center justify-center gap-2"
              >
                <CheckCircleIcon size={15} />
                {redeeming ? 'Verifying…' : 'Verify my email'}
              </button>
              <Link
                to="/login"
                className="flex items-center justify-center gap-1.5 text-sm text-primary-400 hover:text-primary-300 font-medium transition-colors"
              >
                Back to sign in
              </Link>
            </div>
          ) : (
            <>
              {/* The address the link was sent to */}
              <div className="flex items-center gap-3 px-4 py-3 rounded-xl bg-surface-900/60 border border-surface-700/40">
                <div className="w-9 h-9 rounded-lg bg-primary-500/10 border border-primary-500/20 flex items-center justify-center flex-shrink-0">
                  <MailIcon size={17} className="text-primary-400" />
                </div>
                <div className="min-w-0">
                  <p className="text-xs text-surface-500">Verification link sent to</p>
                  <p className="text-sm font-medium text-surface-100 truncate">{email || 'your email address'}</p>
                </div>
              </div>

              {/* Live status */}
              <div className="flex items-center gap-2.5 px-4 py-3 rounded-xl bg-amber-500/10 border border-amber-500/20">
                <span className="relative flex h-2.5 w-2.5 flex-shrink-0">
                  <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-amber-400 opacity-60" />
                  <span className="relative inline-flex rounded-full h-2.5 w-2.5 bg-amber-400" />
                </span>
                <p className="text-sm text-amber-200">
                  {localUnverified && emailEnabled === false
                    ? 'Email is not set up on this server, so no verification mail can be sent. Ask your admin to copy a verification link for you.'
                    : localUnverified
                      ? 'Open the verification link in the email we sent. It works once and expires in 24 hours.'
                      : 'Waiting for verification. Open the link in the email and this page updates automatically.'}
                </p>
              </div>

              {resendSent && (
                <div data-testid="resend-confirmation" className="px-4 py-3 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-emerald-300 text-sm">
                  Verification email sent again. Check your inbox (and spam folder).
                </div>
              )}
              {error && (
                <div className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
                  {error}
                </div>
              )}

              <div className="flex flex-col gap-2.5 pt-1">
                <button
                  type="button"
                  onClick={handleResend}
                  disabled={sending || (localUnverified && emailEnabled === false)}
                  className="btn-primary w-full disabled:opacity-50"
                >
                  <RefreshCwIcon size={15} className={sending ? 'animate-spin' : ''} />
                  {sending ? 'Sending…' : 'Resend verification email'}
                </button>
                <p className="text-center text-sm text-surface-400">
                  Didn't get it? Check your spam folder, or{' '}
                  <button
                    type="button"
                    onClick={handleResend}
                    disabled={sending}
                    className="text-primary-400 hover:text-primary-300 font-medium transition-colors"
                  >
                    send it again
                  </button>
                </p>
              </div>
            </>
          )}

          <div className="pt-2 border-t border-surface-800">
            <Link
              to="/dashboard"
              className="w-full flex items-center justify-center gap-1.5 text-sm text-surface-400 hover:text-surface-200 transition-colors"
            >
              Continue to dashboard
              <ArrowRightIcon size={14} />
            </Link>
          </div>
    </AuthLayout>
  )
}
