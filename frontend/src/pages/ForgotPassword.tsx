import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowLeftIcon, CheckCircleIcon, MailIcon, RefreshCwIcon } from '@/components/Icons'
import { apiErrorMessage, errorCode } from '@/types/api'
import AuthLayout from '@/components/AuthLayout'
import { sendPasswordResetEmailWrapper } from '@/services/firebase'
import { fetchSetupStatus, type SetupStatus } from '@/services/demo'
import api from '@/services/api'

export default function ForgotPassword() {
  const [email, setEmail] = useState('')
  const [submitted, setSubmitted] = useState(false)
  const [loading, setLoading] = useState(false)
  const [resending, setResending] = useState(false)
  const [error, setError] = useState('')
  // Local accounts reset through this server when email is set up in
  // Settings, Email. Firebase accounts reset through Firebase. The
  // setup status says which world this instance is in.
  const [setupStatus, setSetupStatus] = useState<SetupStatus | null>(null)
  const statusPromise = useRef<Promise<SetupStatus | null> | null>(null)

  useEffect(() => {
    statusPromise.current = fetchSetupStatus()
      .then((status) => {
        setSetupStatus(status)
        return status
      })
      .catch(() => null)
  }, [])

  const localMode = (status: SetupStatus | null) =>
    status?.local_auth_available === true && status?.firebase_configured !== true
  const emailOff =
    setupStatus !== null && localMode(setupStatus) && setupStatus.email_enabled !== true

  const send = async (address: string) => {
    const status = setupStatus ?? (await statusPromise.current)
    if (localMode(status)) {
      // The server answers the same whether the account exists or
      // not, and says plainly when email is off.
      const { data } = await api.post('/auth/password-reset/request', {
        email: address,
      })
      if (data?.email_enabled === false) {
        throw new Error(
          data?.message ||
            'Password reset by email is not set up on this server. Ask your admin to copy a reset link for you.',
        )
      }
      return
    }
    await sendPasswordResetEmailWrapper(address)
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    setLoading(true)
    try {
      await send(email.trim())
      setSubmitted(true)
    } catch (err: unknown) {
      const code: string = errorCode(err)
      // Anti-enumeration: unknown accounts (auth/user-not-found) show the
      // same success screen as real ones - never reveal which emails exist.
      if (code.includes('user-not-found')) {
        setSubmitted(true)
      } else if (code.includes('invalid-email')) {
        setError('Please enter a valid email address.')
      } else if (code.includes('too-many-requests')) {
        setError('Too many requests. Please wait a minute and try again.')
      } else if (err instanceof Error && err.message.includes('not set up')) {
        setError(err.message)
      } else {
        setError(apiErrorMessage(err, 'Could not send the reset email. Please try again.'))
      }
    } finally {
      setLoading(false)
    }
  }

  const handleResend = async () => {
    setError('')
    setResending(true)
    try {
      await send(email.trim())
    } catch (err: unknown) {
      const code: string = errorCode(err)
      if (code.includes('invalid-email')) {
        setError('Please enter a valid email address.')
      } else if (code.includes('too-many-requests')) {
        setError('Too many requests. Please wait a minute and try again.')
      } else if (!code.includes('user-not-found')) {
        setError(apiErrorMessage(err, 'Could not resend the email. Please try again.'))
      }
    } finally {
      setResending(false)
    }
  }

  return (
    <AuthLayout eyebrow="AgentOS | account recovery" title={submitted ? 'Check your inbox' : 'Reset your password'} subtitle={submitted ? 'A password reset link is on its way.' : "Enter your email and we'll send you a link to set a new password."}>
          {submitted ? (
            <div className="flex flex-col items-center py-4 space-y-4">
              <div className="w-16 h-16 rounded-full bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center">
                <CheckCircleIcon size={30} className="text-emerald-400" />
              </div>
              <p className="text-sm text-surface-300 text-center leading-relaxed">
                If an account exists for <span className="font-medium text-surface-100">{email.trim() || 'your email'}</span>,
                a reset link has been sent to it. It expires soon, so use it right away. Check your spam folder if you don't see it.
              </p>
              <button
                type="button"
                onClick={handleResend}
                disabled={resending}
                className="btn-primary w-full flex items-center justify-center gap-2"
              >
                <RefreshCwIcon size={15} className={resending ? 'animate-spin' : ''} />
                {resending ? 'Resending…' : 'Resend email'}
              </button>
              <Link
                to="/login"
                className="flex items-center gap-1.5 text-sm text-primary-400 hover:text-primary-300 font-medium transition-colors"
              >
                <ArrowLeftIcon size={14} />
                Back to sign in
              </Link>
            </div>
          ) : emailOff ? (
            <div className="space-y-4">
              <div className="px-4 py-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-amber-200 text-sm">
                Password reset by email is not set up on this server. Ask
                your admin to copy a reset link for you from Settings,
                Email.
              </div>
              <Link
                to="/login"
                className="flex items-center justify-center gap-1.5 text-sm text-primary-400 hover:text-primary-300 font-medium transition-colors"
              >
                <ArrowLeftIcon size={14} />
                Back to sign in
              </Link>
            </div>
          ) : (
            <>
              {error && (
                <div className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
                  {error}
                </div>
              )}

              <form onSubmit={handleSubmit} className="space-y-4">
                <div>
                  <label className="block text-sm font-medium text-surface-300 mb-1.5">Email</label>
                  <div className="relative">
                    <MailIcon className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-surface-500" />
                    <input
                      type="email"
                      placeholder="you@example.com"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      className="input-field pl-10"
                      required
                      autoFocus
                    />
                  </div>
                </div>

                <button
                  type="submit"
                  disabled={loading}
                  className="btn-primary w-full flex items-center justify-center gap-2"
                >
                  {loading ? (
                    <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                  ) : (
                    <MailIcon size={16} />
                  )}
                  {loading ? 'Sending…' : 'Send reset link'}
                </button>
              </form>

              <p className="text-center text-sm text-surface-400">
                Remembered it?{' '}
                <Link to="/login" className="text-primary-400 hover:text-primary-300 font-medium transition-colors">
                  Sign in
                </Link>
              </p>
            </>
          )}
    </AuthLayout>
  )
}
