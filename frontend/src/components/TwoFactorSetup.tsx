import { useEffect, useState } from 'react'
import {
  startTwoFactorSetup,
  verifyTwoFactorSetup,
  type TwoFactorSetup as SetupData,
  type TwoFactorVerifyResult,
} from '@/services/twoFactor'
import { apiErrorDetail } from '@/utils/apiError'

/** TOTP enrolment: scan the QR code, type the 6-digit code, save the backup codes.
 *
 * Used on the Profile page (signed-in) and on the Login page (login-time
 * enrolment, when the instance requires 2FA and the account has none yet -
 * then `challengeToken` is passed and verify returns a session token too).
 * The secret and QR code are shown exactly once: the server never sends
 * them again. Layout is mobile-first: stacked, full-width inputs on a
 * phone, QR + secret side by side from sm: up.
 */
export default function TwoFactorSetup({
  challengeToken,
  onDone,
  onCancel,
}: {
  challengeToken?: string
  onDone?: (result: TwoFactorVerifyResult) => void
  onCancel?: () => void
}) {
  const [setup, setSetup] = useState<SetupData | null>(null)
  const [loadError, setLoadError] = useState('')
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [backupCodes, setBackupCodes] = useState<string[] | null>(null)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let cancelled = false
    startTwoFactorSetup(challengeToken)
      .then((data) => {
        if (!cancelled) setSetup(data)
      })
      .catch((err) => {
        if (!cancelled) setLoadError(apiErrorDetail(err) || 'Could not start two-factor setup.')
      })
    return () => {
      cancelled = true
    }
  }, [challengeToken])

  const handleVerify = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    setBusy(true)
    try {
      const result = await verifyTwoFactorSetup(code.trim(), challengeToken)
      setBackupCodes(result.backup_codes)
      onDone?.(result)
    } catch (err) {
      setError(apiErrorDetail(err) || 'That code was not accepted. Try again.')
    } finally {
      setBusy(false)
    }
  }

  const copySecret = async () => {
    if (!setup) return
    try {
      await navigator.clipboard.writeText(setup.secret)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      setCopied(false)
    }
  }

  if (backupCodes) {
    return (
      <div className="space-y-3 min-w-0">
        <h3 className="font-medium">Two-factor authentication is on</h3>
        <p className="text-sm text-surface-400 break-words">
          Save these backup codes somewhere safe. Each one works once, when your authenticator app is not
          available. You will not see them again.
        </p>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
          {backupCodes.map((c) => (
            <code key={c} className="px-2 py-1.5 rounded-lg bg-surface-900 border border-surface-700/50 text-sm text-center break-all">
              {c}
            </code>
          ))}
        </div>
        {onDone && (
          <button type="button" onClick={() => onDone({ backup_codes: backupCodes })} className="btn-primary w-full sm:w-auto">
            Done
          </button>
        )}
      </div>
    )
  }

  if (loadError) {
    return (
      <div className="space-y-3 min-w-0">
        <p className="text-sm text-red-400 break-words">{loadError}</p>
        {onCancel && (
          <button type="button" onClick={onCancel} className="btn-secondary">
            Back
          </button>
        )}
      </div>
    )
  }

  if (!setup) {
    return <div className="glass-panel p-6 animate-pulse h-48" aria-label="Loading two-factor setup" />
  }

  return (
    <form onSubmit={handleVerify} className="space-y-4 min-w-0">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start">
        <img
          src={setup.qr_svg_data_uri}
          alt="QR code to scan with your authenticator app"
          className="w-40 h-40 rounded-xl bg-white p-2 flex-shrink-0 self-center sm:self-start"
        />
        <div className="min-w-0 space-y-2">
          <p className="text-sm text-surface-300 break-words">
            Scan this code with your authenticator app (Google Authenticator, Authy, 1Password), or enter the
            secret by hand.
          </p>
          <div className="flex items-center gap-2 min-w-0">
            <code className="px-2 py-1.5 rounded-lg bg-surface-900 border border-surface-700/50 text-sm break-all min-w-0">
              {setup.secret}
            </code>
            <button
              type="button"
              onClick={copySecret}
              className="btn-secondary flex-shrink-0"
              aria-label="Copy secret"
            >
              {copied ? 'Copied' : 'Copy'}
            </button>
          </div>
        </div>
      </div>
      {error && (
        <div data-testid="twofa-error" className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
          {error}
        </div>
      )}
      <div>
        <label htmlFor="twofa-code" className="block text-sm font-medium text-surface-300 mb-1.5">
          6-digit code from your authenticator app
        </label>
        <input
          id="twofa-code"
          inputMode="numeric"
          autoComplete="one-time-code"
          placeholder="123456"
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/[^0-9]/g, '').slice(0, 6))}
          className="input-field w-full sm:w-48"
          required
        />
      </div>
      <div className="flex flex-col gap-2 sm:flex-row">
        <button type="submit" disabled={busy || code.length !== 6} className="btn-primary disabled:opacity-50 w-full sm:w-auto">
          {busy ? 'Verifying...' : 'Verify and turn on'}
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel} className="btn-secondary w-full sm:w-auto">
            Cancel
          </button>
        )}
      </div>
    </form>
  )
}
