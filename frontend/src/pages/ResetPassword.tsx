import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ArrowLeftIcon, CheckCircleIcon, LockIcon } from '@/components/Icons'
import { apiErrorMessage } from '@/types/api'
import AuthLayout from '@/components/AuthLayout'
import api from '@/services/api'

/** Set a new password from an emailed or admin copied reset link.
 * Local accounts only. The token is redeemed by POST on submit, never
 * on page load, so a mail scanner prefetching the link cannot burn
 * it. No auto login afterwards: the user signs in with the new
 * password. */
export default function ResetPassword() {
  const [searchParams] = useSearchParams()
  const token = searchParams.get('token') || ''
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [done, setDone] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    if (password !== confirm) {
      setError('The two passwords do not match.')
      return
    }
    setLoading(true)
    try {
      await api.post('/auth/password-reset/redeem', {
        token,
        new_password: password,
      })
      setDone(true)
    } catch (err: unknown) {
      setError(
        apiErrorMessage(
          err,
          'That reset link is invalid, expired, or already used. Ask for a fresh one.',
        ),
      )
    } finally {
      setLoading(false)
    }
  }

  return (
    <AuthLayout
      eyebrow="AgentOS | account recovery"
      title={done ? 'Password changed' : 'Set a new password'}
      subtitle={
        done
          ? 'Sign in with the new password.'
          : 'This link works once. Other sessions are signed out when you finish.'
      }
    >
      {done ? (
        <div className="flex flex-col items-center py-4 space-y-4">
          <div className="w-16 h-16 rounded-full bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center">
            <CheckCircleIcon size={30} className="text-emerald-400" />
          </div>
          <p className="text-sm text-surface-300 text-center">
            Your password has been changed.
          </p>
          <Link to="/login" className="btn-primary w-full flex items-center justify-center gap-2">
            Back to sign in
          </Link>
        </div>
      ) : !token ? (
        <div className="space-y-4">
          <p className="text-sm text-surface-300 text-center">
            This page needs a reset link. Ask for a fresh one, or ask your
            admin to copy a link for you.
          </p>
          <Link
            to="/forgot-password"
            className="btn-primary w-full flex items-center justify-center gap-2"
          >
            Ask for a reset link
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
              <label htmlFor="reset-new-password" className="block text-sm font-medium text-surface-300 mb-1.5">
                New password
              </label>
              <div className="relative">
                <LockIcon className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-surface-500" />
                <input
                  id="reset-new-password"
                  type="password"
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="input-field pl-10"
                  required
                  autoFocus
                />
              </div>
            </div>
            <div>
              <label htmlFor="reset-confirm-password" className="block text-sm font-medium text-surface-300 mb-1.5">
                Confirm new password
              </label>
              <div className="relative">
                <LockIcon className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-surface-500" />
                <input
                  id="reset-confirm-password"
                  type="password"
                  autoComplete="new-password"
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                  className="input-field pl-10"
                  required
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
                <LockIcon size={16} />
              )}
              {loading ? 'Saving…' : 'Set new password'}
            </button>
          </form>
          <p className="text-center text-sm text-surface-400">
            <Link
              to="/login"
              className="inline-flex items-center gap-1.5 text-primary-400 hover:text-primary-300 font-medium transition-colors"
            >
              <ArrowLeftIcon size={14} />
              Back to sign in
            </Link>
          </p>
        </>
      )}
    </AuthLayout>
  )
}
