import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  fetchTwoFactorStatus,
  disableTwoFactor,
  regenerateBackupCodes,
} from '@/services/twoFactor'
import { toast } from '@/stores/toastStore'
import { apiErrorDetail } from '@/utils/apiError'
import TwoFactorSetup from './TwoFactorSetup'
import { keys } from '@/api/keys'

/** Two-factor auth in Settings, Security tab: status, enrolment, backup codes, off switch.
 *
 * Enrolment is TOTP (any authenticator app). Backup codes are the recovery
 * path when the authenticator is lost; an admin can also reset 2FA for a
 * user. When the instance requires 2FA, the section says so plainly.
 * Layout is mobile-first: stacked rows, full-width buttons on a phone.
 */
export default function TwoFactorSection() {
  const qc = useQueryClient()
  const [showSetup, setShowSetup] = useState(false)
  const [showDisable, setShowDisable] = useState(false)
  const [disableCode, setDisableCode] = useState('')
  const [disableError, setDisableError] = useState('')
  const [newCodes, setNewCodes] = useState<string[] | null>(null)
  const [showRegenerate, setShowRegenerate] = useState(false)
  const [regenerateCode, setRegenerateCode] = useState('')

  const { data: status, isLoading } = useQuery({
    queryKey: keys.twofaStatus,
    queryFn: fetchTwoFactorStatus,
    retry: false,
  })

  const invalidate = () => qc.invalidateQueries({ queryKey: keys.twofaStatus })

  const disable = useMutation({
    mutationFn: (code: string) => disableTwoFactor(code),
    onSuccess: () => {
      setShowDisable(false)
      setDisableCode('')
      invalidate()
      toast.success('Two-factor authentication off', 'Your account no longer asks for a code at sign-in.')
    },
    onError: (err) => setDisableError(apiErrorDetail(err) || 'That code was not accepted.'),
  })

  const regenerate = useMutation({
    mutationFn: (code: string) => regenerateBackupCodes(code),
    onSuccess: (codes) => {
      setNewCodes(codes)
      setShowRegenerate(false)
      setRegenerateCode('')
      invalidate()
      toast.success('New backup codes', 'The old backup codes no longer work. Save the new ones.')
    },
    onError: (err) => toast.error('Could not make new backup codes', apiErrorDetail(err) || 'Try again.'),
  })

  if (isLoading || !status) return null

  return (
    <section className="glass-panel p-6 min-w-0">
      <h2 className="font-medium flex items-center gap-2 flex-wrap">
        Two-factor authentication
        <span
          className={`text-[10px] px-2 py-0.5 rounded-full border whitespace-nowrap ${
            status.enabled
              ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
              : 'bg-surface-700/40 text-surface-400 border-surface-600/30'
          }`}
        >
          {status.enabled ? 'On' : 'Off'}
        </span>
        {status.required_by_policy && (
          <span className="text-[10px] px-2 py-0.5 rounded-full border bg-amber-500/10 text-amber-400 border-amber-500/30 whitespace-nowrap">
            Required by this instance
          </span>
        )}
      </h2>
      <p className="text-sm text-surface-400 mt-2 break-words">
        {status.enabled
          ? `Your authenticator app code is asked for at sign-in. ${status.backup_codes_remaining} backup codes left.`
          : status.required_by_policy
            ? 'This instance requires two-factor auth. Set it up now, or your next sign-in will ask you to.'
            : 'Add a second step to sign-in with any authenticator app. Backup codes are your way back in if you lose the app.'}
      </p>

      {newCodes && (
        <div className="mt-4 space-y-2">
          <p className="text-sm text-surface-300">Your new backup codes. Each one works once. Save them now, you will not see them again.</p>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
            {newCodes.map((c) => (
              <code key={c} className="px-2 py-1.5 rounded-lg bg-surface-900 border border-surface-700/50 text-sm text-center break-all">
                {c}
              </code>
            ))}
          </div>
        </div>
      )}

      {status.enabled ? (
        <div className="mt-4 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
          <button
            type="button"
            onClick={() => setShowRegenerate((v) => !v)}
            disabled={regenerate.isPending}
            className="btn-secondary disabled:opacity-50 w-full sm:w-auto"
          >
            {regenerate.isPending ? 'Making codes...' : 'New backup codes'}
          </button>
          <button
            type="button"
            onClick={() => { setShowDisable((v) => !v); setDisableError('') }}
            className="btn-secondary w-full sm:w-auto"
          >
            Turn off
          </button>
        </div>
      ) : showSetup ? (
        <div className="mt-4">
          <TwoFactorSetup
            onDone={() => {
              setShowSetup(false)
              invalidate()
            }}
            onCancel={() => setShowSetup(false)}
          />
        </div>
      ) : (
        <button type="button" onClick={() => setShowSetup(true)} className="btn-primary mt-4 w-full sm:w-auto">
          Set up two-factor auth
        </button>
      )}

      {showRegenerate && status.enabled && (
        <form
          className="mt-4 space-y-3"
          onSubmit={(e) => {
            e.preventDefault()
            regenerate.mutate(regenerateCode.trim())
          }}
        >
          <label htmlFor="twofa-regenerate-code" className="block text-sm font-medium text-surface-300">
            Type a current code from your authenticator app to make new backup codes
          </label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <input
              id="twofa-regenerate-code"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="123456"
              value={regenerateCode}
              onChange={(e) => setRegenerateCode(e.target.value.trim().slice(0, 10))}
              className="input-field w-full sm:w-56"
              required
            />
            <button type="submit" disabled={regenerate.isPending || !regenerateCode} className="btn-primary disabled:opacity-50 w-full sm:w-auto">
              {regenerate.isPending ? 'Making codes...' : 'Make new codes'}
            </button>
          </div>
        </form>
      )}

      {showDisable && status.enabled && (
        <form
          className="mt-4 space-y-3"
          onSubmit={(e) => {
            e.preventDefault()
            setDisableError('')
            disable.mutate(disableCode.trim())
          }}
        >
          <label htmlFor="twofa-disable-code" className="block text-sm font-medium text-surface-300">
            Type a code from your authenticator app (or an unused backup code) to turn it off
          </label>
          {disableError && (
            <div className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
              {disableError}
            </div>
          )}
          <div className="flex flex-col gap-2 sm:flex-row">
            <input
              id="twofa-disable-code"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="123456 or backup code"
              value={disableCode}
              onChange={(e) => setDisableCode(e.target.value.trim().slice(0, 10))}
              className="input-field w-full sm:w-56"
              required
            />
            <button type="submit" disabled={disable.isPending || !disableCode} className="btn-primary disabled:opacity-50 w-full sm:w-auto">
              {disable.isPending ? 'Turning off...' : 'Turn off'}
            </button>
          </div>
        </form>
      )}
    </section>
  )
}
