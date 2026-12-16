import { useCallback, useEffect, useState } from 'react'
import { AlertTriangleIcon, DownloadIcon, TrashIcon, XIcon } from '@/components/Icons'
import api from '@/services/api'
import { firebaseHasPasswordProvider, reauthenticateForSensitiveAction } from '@/services/firebase'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'

interface Methods {
  local_password: boolean
  totp: boolean
  email_code: boolean
  firebase: boolean
}

interface SecurityStatus {
  email?: string
  methods: Methods
  deletion: { scheduled_at: string; execute_after: string; grace_days: number } | null
}

export type ReauthPurpose = 'delete' | 'export' | 'admin_grant' | 'ownership_transfer'
type Purpose = ReauthPurpose
type Method = 'firebase' | 'password' | 'totp' | 'email_code'

const inputCls =
  'w-full rounded-lg bg-surface-900/70 border border-surface-700 px-3 py-2 text-sm text-surface-100 placeholder:text-surface-600 focus:outline-none focus:border-red-500/50'

function methodOptions(m: Methods): { id: Method; label: string }[] {
  const out: { id: Method; label: string }[] = []
  if (m.firebase) out.push({ id: 'firebase', label: 'Confirm with your sign-in' })
  if (m.local_password) out.push({ id: 'password', label: 'Account password' })
  if (m.totp) out.push({ id: 'totp', label: 'Authenticator code' })
  if (m.email_code) out.push({ id: 'email_code', label: 'Code sent to your email' })
  return out
}

/** Reauthentication step shared by export and delete. Being signed in
 * is never enough: the backend wants a fresh password, authenticator
 * code, emailed code, or a Firebase sign-in from the last 5 minutes,
 * and trades it for a 5-minute token bound to this one purpose. */
export function ReauthStep({
  purpose,
  methods,
  onDone,
}: {
  purpose: Purpose
  methods: Methods
  onDone: (reauthToken: string) => void
}) {
  const options = methodOptions(methods)
  const [method, setMethod] = useState<Method>(options[0]?.id ?? 'password')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [codeSent, setCodeSent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const firebaseNeedsPassword = method === 'firebase' && firebaseHasPasswordProvider() === true

  if (options.length === 0) {
    return (
      <p className="text-sm text-surface-400">
        This account has no way to confirm it is you yet. Turn on two-factor
        authentication in the Security tab first, then come back. This change
        cannot go ahead without that confirmation.
      </p>
    )
  }

  const sendCode = async () => {
    setBusy(true)
    setError('')
    try {
      await api.post('/users/me/reauth/code', { purpose })
      setCodeSent(true)
      toast.success('Code sent', 'Check your email for the 6-digit code.')
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not send the code.'))
    } finally {
      setBusy(false)
    }
  }

  const verify = async () => {
    setBusy(true)
    setError('')
    try {
      const body: Record<string, string> = { purpose, method }
      if (method === 'password') body.password = password
      if (method === 'totp' || method === 'email_code') body.code = code
      if (method === 'firebase') {
        body.firebase_id_token = await reauthenticateForSensitiveAction(
          firebaseNeedsPassword ? password : undefined,
        )
      }
      const res = await api.post('/users/me/reauth/verify', body)
      onDone(res.data.reauth_token as string)
    } catch (err) {
      setError(apiErrorMessage(err, 'That confirmation did not check out. Try again.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4">
      <p className="text-sm text-surface-400">
        Confirm it is really you. A signed-in session alone is not enough for
        this.
      </p>
      {options.length > 1 && (
        <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Confirmation method">
          {options.map((o) => (
            <button
              key={o.id}
              type="button"
              role="radio"
              aria-checked={method === o.id}
              onClick={() => setMethod(o.id)}
              className={
                method === o.id
                  ? 'px-3 py-1.5 rounded-lg text-xs font-semibold bg-red-500/15 border border-red-500/40 text-red-300'
                  : 'px-3 py-1.5 rounded-lg text-xs border border-surface-700 text-surface-400 hover:text-surface-200'
              }
            >
              {o.label}
            </button>
          ))}
        </div>
      )}
      {(method === 'password' || firebaseNeedsPassword) && (
        <label className="block">
          <span className="text-xs text-surface-500">Your password</span>
          <input
            type="password"
            autoComplete="current-password"
            className={inputCls}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Enter your password"
          />
        </label>
      )}
      {method === 'firebase' && !firebaseNeedsPassword && (
        <p className="text-xs text-surface-500">
          You will be asked to sign in again with Google to prove it is you.
        </p>
      )}
      {(method === 'totp' || method === 'email_code') && (
        <div className="space-y-2">
          {method === 'email_code' && (
            <button type="button" onClick={() => void sendCode()} disabled={busy} className="btn-secondary text-xs px-3 py-1.5">
              {codeSent ? 'Send a new code' : 'Email me a code'}
            </button>
          )}
          <label className="block">
            <span className="text-xs text-surface-500">
              {method === 'totp' ? 'Authenticator code' : '6-digit email code'}
            </span>
            <input
              inputMode="numeric"
              autoComplete="one-time-code"
              className={inputCls}
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="123456"
            />
          </label>
        </div>
      )}
      {error && <p className="text-xs text-red-400">{error}</p>}
      <button
        type="button"
        onClick={() => void verify()}
        disabled={busy || ((method === 'password' || firebaseNeedsPassword) && !password) || ((method === 'totp' || method === 'email_code') && code.trim().length < 6)}
        className="w-full px-4 py-2 rounded-lg bg-red-600 hover:bg-red-500 text-white text-sm font-semibold disabled:opacity-50"
      >
        {busy ? 'Checking…' : 'Confirm it is me'}
      </button>
    </div>
  )
}

function Modal({
  title,
  onClose,
  children,
}: {
  title: string
  onClose: () => void
  children: React.ReactNode
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-label={title}>
      <div className="absolute inset-0 bg-black/60" onClick={onClose} />
      <div className="relative w-full max-w-md solid-panel p-6 max-h-[90vh] overflow-y-auto">
        <div className="flex items-start justify-between mb-4">
          <h3 className="text-base font-semibold text-surface-100">{title}</h3>
          <button type="button" onClick={onClose} aria-label="Close" className="text-surface-500 hover:text-surface-200">
            <XIcon size={18} />
          </button>
        </div>
        {children}
      </div>
    </div>
  )
}

interface DangerZoneProps {
  accountId?: string
  email?: string
}

/** Danger Zone: export and account deletion, both behind fresh
 * reauthentication. Deletion is multi-step (warn, reauth, type DELETE
 * plus email) and only schedules a 7-day grace period; other sessions
 * are revoked and API keys disabled immediately, and the deletion can
 * be cancelled here until the grace period ends. */
export default function DangerZone({ accountId, email }: DangerZoneProps) {
  const [status, setStatus] = useState<SecurityStatus | null>(null)
  const [flow, setFlow] = useState<null | 'export' | 'delete'>(null)
  const [deleteStep, setDeleteStep] = useState(1)
  const [reauthToken, setReauthToken] = useState('')
  const [confirmText, setConfirmText] = useState('')
  const [confirmEmail, setConfirmEmail] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [scheduledFor, setScheduledFor] = useState('')

  const load = useCallback(async () => {
    try {
      const res = await api.get('/users/me/security-status')
      if (res.data && typeof res.data === 'object' && res.data.methods) {
        setStatus(res.data as SecurityStatus)
      }
    } catch {
      // Status is best-effort chrome; the flows re-check server-side.
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const methods: Methods = status?.methods ?? {
    local_password: false,
    totp: false,
    email_code: false,
    firebase: true,
  }
  const accountEmail = status?.email || email || ''

  const closeFlow = () => {
    setFlow(null)
    setDeleteStep(1)
    setReauthToken('')
    setConfirmText('')
    setConfirmEmail('')
    setReason('')
    setError('')
    setScheduledFor('')
  }

  const doExport = async (token: string) => {
    setBusy(true)
    setError('')
    try {
      const req = await api.post('/users/me/export/request', { reauth_token: token })
      const res = await api.get('/users/me/export/download', {
        params: { token: req.data.download_token },
        responseType: 'blob',
      })
      const blob = new Blob([res.data], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `agentos-export-${accountId ?? 'me'}.json`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      toast.success('Export ready', 'Your data has been downloaded. Secret values are redacted.')
      closeFlow()
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not export your data.'))
    } finally {
      setBusy(false)
    }
  }

  const doScheduleDelete = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await api.post('/users/me/delete/schedule', {
        reauth_token: reauthToken,
        confirm_text: confirmText,
        confirm_email: confirmEmail,
        reason,
      })
      setScheduledFor(res.data.execute_after as string)
      setDeleteStep(4)
      void load()
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not schedule deletion.'))
    } finally {
      setBusy(false)
    }
  }

  const cancelDeletion = async () => {
    setBusy(true)
    try {
      await api.post('/users/me/delete/cancel')
      toast.success('Deletion cancelled', 'Your account stays. API keys were re-enabled.')
      void load()
    } catch (err) {
      toast.error('Could not cancel', apiErrorMessage(err, 'Try again.'))
    } finally {
      setBusy(false)
    }
  }

  const deletion = status?.deletion

  return (
    <div className="space-y-5">
      <div className="glass-panel p-4">
        <div className="flex items-center justify-between text-sm">
          <span className="text-surface-500">Account ID</span>
          <span className="text-surface-300 font-mono text-xs">{accountId}</span>
        </div>
      </div>

      {deletion && (
        <div className="glass-panel p-5 border-red-500/40 space-y-3" role="alert">
          <p className="text-sm font-semibold text-red-300">
            Account deletion is scheduled
          </p>
          <p className="text-xs text-surface-400">
            This account and everything in it will be permanently deleted after{' '}
            {new Date(deletion.execute_after).toLocaleDateString()}. Other
            sessions were signed out and API keys disabled. If this was not
            you, cancel now and change your password.
          </p>
          <button
            type="button"
            onClick={() => void cancelDeletion()}
            disabled={busy}
            className="px-4 py-2 rounded-lg bg-red-600 hover:bg-red-500 text-white text-xs font-semibold disabled:opacity-50"
          >
            {busy ? 'Cancelling…' : 'Cancel deletion, keep my account'}
          </button>
        </div>
      )}

      <div className="glass-panel p-6 space-y-5 border-red-500/20">
        <div className="flex items-center gap-3 pb-4 border-b border-surface-700/30">
          <div className="w-10 h-10 rounded-xl bg-red-500/10 border border-red-500/20 flex items-center justify-center">
            <AlertTriangleIcon size={20} className="text-red-400" />
          </div>
          <div>
            <h2 className="text-lg font-semibold text-surface-100">Danger Zone</h2>
            <p className="text-xs text-surface-500">Data portability & account deletion (GDPR/CCPA)</p>
          </div>
        </div>

        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl bg-surface-900/50 border border-surface-800 p-4">
          <div>
            <p className="text-sm font-medium text-surface-200">Export your data</p>
            <p className="text-xs text-surface-500 mt-0.5">
              Download a JSON snapshot of your workspaces, agents, workflows and
              prompts. You will confirm it is you first, and secret values are
              never included.
            </p>
          </div>
          <button
            type="button"
            onClick={() => setFlow('export')}
            className="btn-secondary flex items-center gap-2 text-xs px-4 py-2 flex-shrink-0"
          >
            <DownloadIcon size={14} />
            Export data
          </button>
        </div>

        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl bg-red-500/5 border border-red-500/20 p-4">
          <div>
            <p className="text-sm font-medium text-red-300">Delete account</p>
            <p className="text-xs text-surface-500 mt-0.5">
              Several confirmation steps, then a 7-day grace period you can
              cancel in. Other sessions are signed out and API keys disabled
              right away. Nothing is deleted on one click.
            </p>
          </div>
          <button
            type="button"
            onClick={() => {
              setDeleteStep(1)
              setFlow('delete')
            }}
            disabled={!!deletion}
            className="px-4 py-2 rounded-lg bg-red-500/10 hover:bg-red-500/20 border border-red-500/30 text-red-400 hover:text-red-300 text-xs font-semibold transition-colors flex items-center gap-2 flex-shrink-0 disabled:opacity-50"
          >
            <TrashIcon size={14} />
            Delete account
          </button>
        </div>
      </div>

      {flow === 'export' && (
        <Modal title="Export your data" onClose={closeFlow}>
          <div className="space-y-4">
            <p className="text-xs text-surface-500">
              The download link works once and expires in 5 minutes. Secret
              values, API keys and passwords are redacted in the file.
            </p>
            <ReauthStep
              purpose="export"
              methods={methods}
              onDone={(t) => void doExport(t)}
            />
            {busy && <p className="text-xs text-surface-500">Preparing your export…</p>}
            {error && <p className="text-xs text-red-400">{error}</p>}
          </div>
        </Modal>
      )}

      {flow === 'delete' && (
        <Modal title={`Delete account, step ${deleteStep} of 4`} onClose={closeFlow}>
          {deleteStep === 1 && (
            <div className="space-y-4">
              <p className="text-sm text-surface-300">
                This permanently deletes your profile, the workspaces you own,
                and everything in them: agents, workflows, prompts, secrets,
                runs and API keys.
              </p>
              <ul className="text-xs text-surface-400 space-y-1.5 list-disc pl-4">
                <li>You will confirm it is really you, then type DELETE and your email.</li>
                <li>Deletion is scheduled 7 days out, not immediate. You can cancel any time before then.</li>
                <li>Other sessions are signed out and API keys disabled immediately.</li>
                <li>Export your data first if you want a copy. There is no undo after the grace period.</li>
              </ul>
              <div className="flex gap-2">
                <button type="button" className="btn-secondary text-xs px-4 py-2 flex-1" onClick={() => setFlow('export')}>
                  Export my data first
                </button>
                <button
                  type="button"
                  className="px-4 py-2 rounded-lg bg-red-600 hover:bg-red-500 text-white text-xs font-semibold flex-1"
                  onClick={() => setDeleteStep(2)}
                >
                  I understand, continue
                </button>
              </div>
            </div>
          )}
          {deleteStep === 2 && (
            <ReauthStep
              purpose="delete"
              methods={methods}
              onDone={(t) => {
                setReauthToken(t)
                setDeleteStep(3)
              }}
            />
          )}
          {deleteStep === 3 && (
            <div className="space-y-4">
              <p className="text-sm text-surface-400">
                Last step. Type <span className="font-mono text-red-300">DELETE</span> and
                your account email ({accountEmail}) to schedule deletion.
              </p>
              <label className="block">
                <span className="text-xs text-surface-500">Type DELETE</span>
                <input className={inputCls} value={confirmText} onChange={(e) => setConfirmText(e.target.value)} placeholder="DELETE" autoComplete="off" />
              </label>
              <label className="block">
                <span className="text-xs text-surface-500">Your account email</span>
                <input className={inputCls} value={confirmEmail} onChange={(e) => setConfirmEmail(e.target.value)} placeholder={accountEmail} autoComplete="off" />
              </label>
              <label className="block">
                <span className="text-xs text-surface-500">Reason (optional)</span>
                <input className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why are you leaving?" maxLength={500} />
              </label>
              {error && <p className="text-xs text-red-400">{error}</p>}
              <button
                type="button"
                onClick={() => void doScheduleDelete()}
                disabled={busy || confirmText.trim() !== 'DELETE' || confirmEmail.trim().toLowerCase() !== accountEmail.toLowerCase()}
                className="w-full px-4 py-2 rounded-lg bg-red-600 hover:bg-red-500 text-white text-sm font-semibold disabled:opacity-50"
              >
                {busy ? 'Scheduling…' : 'Schedule deletion in 7 days'}
              </button>
            </div>
          )}
          {deleteStep === 4 && (
            <div className="space-y-4">
              <p className="text-sm text-surface-300">
                Deletion is scheduled for after{' '}
                {scheduledFor ? new Date(scheduledFor).toLocaleDateString() : 'the grace period'}.
                Other sessions were signed out and API keys disabled.
              </p>
              <p className="text-xs text-surface-400">
                Changed your mind, or this was not you? Cancel from the Danger
                Zone banner any time before then. After that date the account
                and its data are gone for good.
              </p>
              <button type="button" className="btn-secondary text-xs px-4 py-2 w-full" onClick={closeFlow}>
                Done
              </button>
            </div>
          )}
        </Modal>
      )}
    </div>
  )
}
