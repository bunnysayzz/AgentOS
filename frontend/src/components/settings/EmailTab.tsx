import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  copyEmailLink,
  fetchEmailSettings,
  saveEmailSettings,
  sendTestEmail,
  type EmailSettings,
  type EmailSettingsUpdate,
} from '@/services/email'
import { useAuthStore } from '@/stores/authStore'
import { toast } from '@/stores/toastStore'
import { apiErrorDetail } from '@/utils/apiError'
import { keys } from '@/api/keys'
import { CheckIcon, CopyIcon, MailIcon } from '@/components/Icons'

/** Settings, Email (admin only): dynamic SMTP for local accounts.
 *
 * Provider presets pre-fill host, port and TLS, the admin pastes the
 * provider credential, and the password is write only: stored
 * encrypted, never returned, blank on save keeps the saved one.
 * A complete SMTP env set wins and locks the form read only. A
 * partial env set warns and is ignored, never merged. Email off is
 * an honest state, with admin copy links as the fallback. The guest
 * demo never sends mail, test included.
 */
interface Draft {
  provider: string
  host: string
  port: string
  username: string
  password: string
  from_name: string
  from_address: string
  tls_mode: string
  public_url: string
  enabled: boolean
}

function draftFrom(data: EmailSettings): Draft {
  return {
    provider: data.provider,
    host: data.host,
    port: String(data.port),
    username: data.username,
    password: '',
    from_name: data.from_name,
    from_address: data.from_address,
    tls_mode: data.tls_mode,
    public_url: data.public_url,
    enabled: data.enabled,
  }
}

function statusText(data: EmailSettings): string {
  if (data.status === 'demo_disabled') {
    return 'Email is disabled in the guest demo. Nothing is sent from here, test included.'
  }
  if (data.status === 'connected') {
    const last = data.last_test_at
      ? ` Last test ${data.last_test_ok ? 'OK' : 'failed'} at ${new Date(data.last_test_at).toLocaleString()}.`
      : ''
    return `Connected. Mail sends through ${data.host} from ${data.from_address}.${last}`
  }
  if (data.status === 'incomplete') {
    return `Email is almost set up. Still missing: ${data.missing.join(', ')}. Verification and password reset mail stay off until this is complete.`
  }
  return 'Email is off. Verification, password reset and invite mail are disabled. You can still copy invite and reset links by hand below.'
}

export default function EmailTab() {
  const qc = useQueryClient()
  const adminEmail = useAuthStore((s) => s.user?.email) || ''
  const [draft, setDraft] = useState<Draft | null>(null)
  const [testTo, setTestTo] = useState('')
  const [testResult, setTestResult] = useState<{ ok: boolean; detail: string } | null>(null)
  const [copyEmail, setCopyEmail] = useState('')
  const [copyPurpose, setCopyPurpose] = useState<'verify' | 'reset'>('reset')
  const [copiedLink, setCopiedLink] = useState('')
  const [linkCopied, setLinkCopied] = useState(false)

  const { data, isLoading, error, refetch } = useQuery({
    queryKey: keys.emailSettings,
    queryFn: fetchEmailSettings,
    retry: false,
  })

  useEffect(() => {
    if (data && !draft) {
      setDraft(draftFrom(data))
      setTestTo(adminEmail)
    }
  }, [data, draft, adminEmail])

  const refresh = () => qc.invalidateQueries({ queryKey: keys.emailSettings })

  const save = useMutation({
    mutationFn: (updates: EmailSettingsUpdate) => saveEmailSettings(updates),
    onSuccess: (saved) => {
      setDraft(draftFrom(saved))
      refresh()
      toast.success('Email settings saved', statusText(saved))
    },
    onError: (err) => {
      toast.error('Save failed', apiErrorDetail(err) || 'Could not save email settings.')
    },
  })

  const test = useMutation({
    mutationFn: () => {
      const form: EmailSettingsUpdate = draft
        ? {
            provider: draft.provider,
            host: draft.host,
            port: Number(draft.port) || 587,
            username: draft.username,
            password: draft.password || undefined,
            from_name: draft.from_name,
            from_address: draft.from_address,
            tls_mode: draft.tls_mode,
            public_url: draft.public_url,
          }
        : {}
      return sendTestEmail(testTo.trim(), form)
    },
    onSuccess: (result) => {
      setTestResult(result)
      refresh()
    },
    onError: (err) =>
      setTestResult({ ok: false, detail: apiErrorDetail(err) || 'Test email failed.' }),
  })

  const copyLink = useMutation({
    mutationFn: () => copyEmailLink(copyEmail.trim(), copyPurpose),
    onSuccess: (result) => {
      const link = result.link.startsWith('http')
        ? result.link
        : `${window.location.origin}${result.link}`
      setCopiedLink(link)
      setLinkCopied(false)
      toast.success(
        'Link ready',
        `One time ${result.purpose} link for ${result.email}. It expires in ${result.expires_in}.`,
      )
    },
    onError: (err) => {
      toast.error('Could not make a link', apiErrorDetail(err) || 'Try again.')
    },
  })

  // Error first: draft is only set on success, so checking !draft
  // first made every fetch failure render Loading forever (#548).
  if (error && !data) {
    return (
      <p className="text-sm text-red-400">
        {apiErrorDetail(error) ||
          'Email settings could not be loaded. Admin access is required.'}{' '}
        <button
          type="button"
          onClick={() => refetch()}
          className="font-medium underline underline-offset-2"
        >
          Retry
        </button>
      </p>
    )
  }
  if (isLoading || !draft || !data) {
    return <p className="text-sm text-surface-400">Loading email settings…</p>
  }

  const locked = data.read_only || data.demo_suppressed
  const preset = data.presets.find((p) => p.key === draft.provider)
  const set = (key: keyof Draft, value: string | boolean) =>
    setDraft((d) => (d ? { ...d, [key]: value } : d))

  const pickProvider = (key: string) => {
    const next = data.presets.find((p) => p.key === key)
    if (!next) return
    setDraft((d) =>
      d
        ? {
            ...d,
            provider: key,
            host: next.host || d.host,
            port: String(next.port),
            tls_mode: next.tls_mode,
            username: next.username || d.username,
          }
        : d,
    )
  }

  const onSave = () => {
    save.mutate({
      provider: draft.provider,
      host: draft.host.trim(),
      port: Number(draft.port) || 587,
      username: draft.username.trim(),
      password: draft.password || undefined,
      from_name: draft.from_name.trim(),
      from_address: draft.from_address.trim(),
      tls_mode: draft.tls_mode,
      public_url: draft.public_url.trim(),
      enabled: draft.enabled,
    })
  }

  const field = (
    key: keyof Draft,
    label: string,
    desc: string,
    opts?: { type?: string; placeholder?: string; options?: { value: string; label: string }[] },
  ) => (
    <div className="flex flex-col gap-3 py-4 border-b border-surface-700/20 last:border-0 min-w-0 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
      <div className="min-w-0">
        <label htmlFor={`email-${key}`} className="text-sm font-medium block break-words">
          {label}
        </label>
        <p className="text-xs text-surface-500 mt-0.5 break-words">{desc}</p>
      </div>
      {opts?.options ? (
        <select
          id={`email-${key}`}
          value={String(draft[key])}
          disabled={locked}
          onChange={(e) =>
            key === 'provider' ? pickProvider(e.target.value) : set(key, e.target.value)
          }
          className="input-field w-full disabled:opacity-40 sm:w-64 flex-shrink-0"
        >
          {opts.options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      ) : (
        <input
          id={`email-${key}`}
          type={opts?.type ?? 'text'}
          value={String(draft[key])}
          disabled={locked}
          placeholder={opts?.placeholder}
          autoComplete={key === 'password' ? 'new-password' : undefined}
          onChange={(e) => set(key, e.target.value)}
          className="input-field w-full disabled:opacity-40 sm:w-64 flex-shrink-0"
        />
      )}
    </div>
  )

  return (
    <div className="space-y-6 min-w-0">
      <section className="glass-panel px-6 py-2 min-w-0">
        <h2 className="font-medium pt-4 flex items-center gap-2 flex-wrap">
          <MailIcon size={16} />
          Email
          <span
            className={`text-[10px] px-2 py-0.5 rounded-full border whitespace-nowrap ${
              data.status === 'connected'
                ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
                : 'bg-amber-500/10 text-amber-400 border-amber-500/30'
            }`}
          >
            {data.status === 'connected'
              ? 'Connected'
              : data.status === 'demo_disabled'
                ? 'Demo, mail off'
                : data.status === 'incomplete'
                  ? 'Incomplete'
                  : 'Off'}
          </span>
          {data.read_only && (
            <span className="text-[10px] px-2 py-0.5 rounded-full border bg-sky-500/10 text-sky-400 border-sky-500/30 whitespace-nowrap">
              Managed by environment variables
            </span>
          )}
        </h2>
        <p className="text-sm text-surface-300 break-words" role="status">
          {statusText(data)}
        </p>
        {data.read_only && (
          <p className="text-xs text-surface-500 break-words mt-1">
            SMTP_HOST and friends are set in the environment, so this form is read
            only. Unset them to edit email settings here.
          </p>
        )}
        {data.warnings.map((warning) => (
          <p
            key={warning}
            className="text-xs text-amber-300 break-words mt-2 px-3 py-2 rounded-lg bg-amber-500/10 border border-amber-500/20"
          >
            {warning}
          </p>
        ))}
        <p className="text-xs text-surface-500 break-words mt-2">
          Sending from your own domain needs the SPF and DKIM DNS records your
          provider shows you, or mail lands in spam. Gmail with an app password
          skips DNS and sends from your Gmail address.
        </p>

        {field('provider', 'Provider', preset?.help || 'Pick a provider, then paste its credential.', {
          options: data.presets.map((p) => ({ value: p.key, label: p.label })),
        })}
        {field('host', 'SMTP host', 'The provider mail server.', {
          placeholder: 'smtp.resend.com',
        })}
        {field('port', 'Port', '587 for STARTTLS, 465 for implicit TLS.', { type: 'number' })}
        {field('username', 'Username', preset?.username_hint || 'SMTP login, if the provider needs one.')}
        {field(
          'password',
          'Password',
          data.password_set
            ? 'A password is saved, stored encrypted and never shown. Leave blank to keep it, or type a new one to replace it.'
            : 'Stored encrypted, never shown again.',
          {
            type: 'password',
            placeholder: data.password_set ? 'Saved, enter a new one to replace it' : 'Provider password or API key',
          },
        )}
        {field('from_name', 'From name', 'Name shown next to the from address.', {
          placeholder: 'AgentOS',
        })}
        {field('from_address', 'From address', 'Address mail is sent from. It must belong to a domain or account the provider lets you send as.', {
          type: 'email',
          placeholder: 'noreply@example.com',
        })}
        {field('tls_mode', 'TLS', 'STARTTLS on port 587 is the common setup. None sends the password in plain text, local relays only.', {
          options: [
            { value: 'starttls', label: 'STARTTLS (587)' },
            { value: 'implicit', label: 'Implicit TLS (465)' },
            { value: 'none', label: 'None, plain text' },
          ],
        })}
        {draft.tls_mode === 'none' && (
          <p className="text-xs text-red-300 break-words px-3 py-2 rounded-lg bg-red-500/10 border border-red-500/20">
            TLS is off. The password and mail content travel in plain text. Only
            use this for a local relay you control.
          </p>
        )}
        {field('public_url', 'Public URL', 'Where users open this instance, like https://agentos.example.com. Verification and reset links are built from it.', {
          placeholder: 'https://agentos.example.com',
        })}

        <div className="flex items-center justify-between gap-4 py-4 border-b border-surface-700/20">
          <div className="min-w-0">
            <label htmlFor="email-enabled" className="text-sm font-medium block">
              Email enabled
            </label>
            <p className="text-xs text-surface-500 mt-0.5">
              Off means no mail sends, even with a provider saved.
            </p>
          </div>
          <input
            id="email-enabled"
            type="checkbox"
            checked={draft.enabled}
            disabled={locked}
            onChange={(e) => set('enabled', e.target.checked)}
            className="w-5 h-5 flex-shrink-0 disabled:opacity-40"
          />
        </div>

        <div className="flex flex-col gap-2 py-4 sm:flex-row sm:items-center sm:gap-3">
          <button
            onClick={onSave}
            disabled={locked || save.isPending}
            className="btn-primary flex items-center justify-center gap-2 disabled:opacity-50 w-full sm:w-auto"
          >
            {save.isPending ? (
              <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
            ) : (
              <CheckIcon size={15} />
            )}
            Save email settings
          </button>
          {data.password_set && !locked && (
            <button
              onClick={() => save.mutate({ clear_password: true })}
              disabled={save.isPending}
              className="btn-secondary disabled:opacity-50 w-full sm:w-auto"
            >
              Remove saved password
            </button>
          )}
        </div>

        <div className="border-t border-surface-700/20 py-4">
          <p className="text-sm font-medium">Send test email</p>
          <p className="text-xs text-surface-500 mt-0.5 break-words">
            Uses the values in the form, saved or not, so you can fix errors
            before saving. A blank password uses the saved one.
          </p>
          <div className="flex flex-col gap-2 mt-3 sm:flex-row sm:items-center">
            <label htmlFor="email-test-to" className="sr-only">
              Test email recipient
            </label>
            <input
              id="email-test-to"
              type="email"
              value={testTo}
              disabled={data.demo_suppressed}
              onChange={(e) => setTestTo(e.target.value)}
              placeholder="you@example.com"
              className="input-field w-full disabled:opacity-40 sm:w-64"
            />
            <button
              onClick={() => test.mutate()}
              disabled={data.demo_suppressed || test.isPending || !testTo.trim()}
              className="btn-secondary disabled:opacity-50 w-full sm:w-auto"
            >
              {test.isPending ? 'Sending…' : 'Send test email'}
            </button>
          </div>
          {testResult && (
            <p
              role="status"
              className={`text-xs break-words mt-2 ${testResult.ok ? 'text-emerald-400' : 'text-red-400'}`}
            >
              {testResult.ok ? 'OK: ' : 'Failed: '}
              {testResult.detail}
            </p>
          )}
        </div>
      </section>

      <section className="glass-panel px-6 py-4 min-w-0">
        <h2 className="font-medium">Copy a link by hand</h2>
        <p className="text-xs text-surface-500 mt-1 break-words">
          When email is off, or a user cannot get mail, make a one time link
          here and hand it over yourself. Workspace invite links work the same
          way from the Members page. Links are shown once, to you only.
        </p>
        <div className="flex flex-col gap-2 mt-3 sm:flex-row sm:items-center">
          <label htmlFor="email-copy-address" className="sr-only">
            Account email
          </label>
          <input
            id="email-copy-address"
            type="email"
            value={copyEmail}
            onChange={(e) => setCopyEmail(e.target.value)}
            placeholder="user@example.com"
            className="input-field w-full sm:w-64"
          />
          <label htmlFor="email-copy-purpose" className="sr-only">
            Link purpose
          </label>
          <select
            id="email-copy-purpose"
            value={copyPurpose}
            onChange={(e) => setCopyPurpose(e.target.value as 'verify' | 'reset')}
            className="input-field w-full sm:w-48"
          >
            <option value="reset">Password reset</option>
            <option value="verify">Verify email</option>
          </select>
          <button
            onClick={() => copyLink.mutate()}
            disabled={copyLink.isPending || !copyEmail.trim()}
            className="btn-secondary disabled:opacity-50 w-full sm:w-auto"
          >
            {copyLink.isPending ? 'Making link…' : 'Make link'}
          </button>
        </div>
        {copiedLink && (
          <div className="mt-3 px-3 py-2.5 rounded-xl bg-emerald-500/10 border border-emerald-500/20">
            <p className="text-emerald-300 text-xs font-medium mb-1.5">
              One time link, copy it now. It is only shown once.
            </p>
            <div className="flex items-center gap-2 min-w-0">
              <code className="flex-1 min-w-0 truncate text-xs text-surface-300 bg-surface-900/60 rounded-lg px-2 py-1.5">
                {copiedLink}
              </code>
              <button
                type="button"
                onClick={() => {
                  navigator.clipboard.writeText(copiedLink)
                  setLinkCopied(true)
                  setTimeout(() => setLinkCopied(false), 2000)
                }}
                className="btn-secondary flex items-center gap-1.5 flex-shrink-0"
              >
                <CopyIcon size={13} />
                {linkCopied ? 'Copied' : 'Copy link'}
              </button>
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
