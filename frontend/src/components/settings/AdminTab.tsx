import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { fetchDeploymentSettings, saveDeploymentSettings, exportSettings, type DeploymentSetting } from '@/services/demo'
import { saveStorageSettings, testStorageConnection } from '@/services/storage'
import api from '@/services/api'
import { fetchStorageSettingsGraphQL } from '@/services/graphql'
import { useAuthStore } from '@/stores/authStore'
import { SettingsIcon, DownloadIcon, CheckIcon } from '@/components/Icons'
import { toast } from '@/stores/toastStore'
import { apiErrorDetail } from '@/utils/apiError'
import { keys } from '@/api/keys'
import HostedCapsSection from '@/components/settings/HostedCapsSection'

/** Admin Settings: deployment posture, editable live.
 *
 * A setting shows a source badge only when it is locked by env or
 * file; saved, default and local-mode values are the normal state and
 * carry no badge, so a badge always means "locked, change it
 * elsewhere". Every setting still shows its locked state and an
 * honest status badge: Live means the setting is actually enforced
 * somewhere in the app, Not available means the control does not
 * exist yet in this build. No setting here is a fake control.
 * Changes apply immediately, no restart, no file edit (LibreChat /
 * Open WebUI pattern). Secrets never appear here - keys live in env only.
 * SSO and 2FA are live: the Single sign-on section configures OIDC
 * (client secret stays env-only), the Auth & access section can require
 * 2FA for everyone, and enrolment lives on each user's Settings page, Security tab.
 *
 * Layout is mobile-first: stacked rows, full-width inputs and buttons on
 * a phone, side-by-side controls from sm: up, 44px touch targets on the
 * toggles. Nothing on this page scrolls sideways at 360px.
 */
const FIELD_LABELS: Record<string, { label: string; desc: string; live: string; kind: 'bool' | 'text' | 'number' }> = {
  guest_enabled: { label: 'Guest access', desc: 'Visitors browse the demo workspace without an account. Affects guests only.', live: 'Enforced on every guest read', kind: 'bool' },
  demo_enabled: { label: 'Demo mode', desc: 'Seeds the demo workspace so guests can chat with demo agents. Affects guests and the demo workspace.', live: 'Enforced in demo chat and the reset loop', kind: 'bool' },
  registration_open: { label: 'Registration open', desc: 'Anyone can create an account. Keep it closed unless you want public signups.', live: 'Enforced at sign-in', kind: 'bool' },
  gallery_public: { label: 'Gallery public', desc: 'Published agents are visible without signing in. Affects visitors and guests.', live: 'Enforced on the gallery', kind: 'bool' },
  default_provider: { label: 'Default provider', desc: 'Provider new agents use by default. Affects the New Agent form only, existing agents keep theirs.', live: 'Seeds the New Agent form', kind: 'text' },
  default_model: { label: 'Default model', desc: 'Model new agents use by default. Affects the New Agent form only, existing agents keep theirs.', live: 'Seeds the New Agent form', kind: 'text' },
  demo_budget_monthly_usd: { label: 'Demo budget / month (USD)', desc: 'Spending cap for the demo workspace each month. Affects demo chat only.', live: 'Enforced by the demo budget check', kind: 'number' },
  demo_budget_daily_usd: { label: 'Demo budget / day (USD)', desc: 'Spending cap for the demo workspace each day. Affects demo chat only.', live: 'Enforced by the demo budget check', kind: 'number' },
  guest_chat_per_minute: { label: 'Guest chat / minute', desc: 'How many demo chat messages one visitor can send per minute. Affects guests only.', live: 'Enforced by the demo rate limit', kind: 'number' },
  guest_chat_per_hour: { label: 'Guest chat / hour', desc: 'How many demo chat messages one visitor can send per hour. Affects guests only.', live: 'Enforced by the demo rate limit', kind: 'number' },
  password_min_length: { label: 'Minimum password length', desc: 'Shortest password accepted at registration and on password change. Affects everyone signing up or changing a password. Firebase still needs at least 6.', live: 'Enforced on Register and Profile', kind: 'number' },
  session_timeout_hours: { label: 'Session timeout (hours)', desc: 'How long a sign-in stays valid before the server ends it and asks you to sign in again. Affects every signed-in user. Local sessions are ended server-side; Firebase tokens still refresh hourly underneath, so for Firebase sign-ins the app session check still applies it.', live: 'Enforced server-side for local sessions', kind: 'number' },
  max_sessions_per_user: { label: 'Max sessions per user', desc: 'How many devices or browsers one account can stay signed in on at once. A further sign-in is refused until one of the existing sessions is signed out (or all sessions are ended from POST /auth/logout-all).', live: 'Enforced server-side at sign-in', kind: 'number' },
  allow_user_provider_keys: { label: 'Allow users to add their own provider keys', desc: 'When on, any signed-in user can store an instance provider key. When off, only admins can. Affects instance provider keys only, workspace overrides always work.', live: 'Enforced on provider write API', kind: 'bool' },
  artifact_max_size_mb: { label: 'Artifact max size (MB)', desc: 'Largest artifact content the instance accepts. Affects artifact creation in every workspace.', live: 'Enforced on artifact create', kind: 'number' },
  telemetry_retention_days: { label: 'Telemetry retention (days)', desc: 'How long execution telemetry is kept before it is pruned. Affects stored telemetry only.', live: 'Enforced by the daily pruner', kind: 'number' },
  audit_retention_days: { label: 'Audit log retention (days)', desc: 'How long admin audit entries and audit logs are kept before they are pruned. Affects stored audit rows only.', live: 'Enforced by the daily pruner', kind: 'number' },
  instance_name: { label: 'Instance name', desc: 'Name shown in the sidebar, browser tab and on the login and register pages. Affects everyone who sees the app.', live: 'Shown in sidebar, tab and auth pages', kind: 'text' },
  instance_tagline: { label: 'Instance tagline', desc: 'Short line under the instance name in the sidebar and on the auth pages. Leave it empty to show the default.', live: 'Shown in sidebar and auth pages', kind: 'text' },
  demo_reset_enabled: { label: 'Demo workspace resets', desc: 'Reset the demo workspace on schedule, wiping guest data. Affects the demo workspace only. Manual reset by an admin still works when this is off.', live: 'Enforced in the reset loop', kind: 'bool' },
  sso_enabled: { label: 'Single sign-on (OIDC)', desc: 'Offer "Sign in with SSO" on the login page, using any OpenID Connect provider (Keycloak, Authentik, Okta, Google). The issuer URL and client id below must be set, and the client secret must be set as the AGENTOS_SSO_CLIENT_SECRET env var - it is never stored here and never shown.', live: 'Enforced on the login page and the SSO callback', kind: 'bool' },
  sso_issuer_url: { label: 'SSO issuer URL', desc: 'The identity provider that publishes the OIDC discovery document, e.g. https://login.example.com/realms/agentos. Affects SSO sign-in only.', live: 'Read at SSO login', kind: 'text' },
  sso_client_id: { label: 'SSO client id', desc: 'The client id this instance registered at the identity provider. Affects SSO sign-in only.', live: 'Read at SSO login', kind: 'text' },
  sso_scopes: { label: 'SSO scopes', desc: 'Scopes asked for at the identity provider, space separated. Defaults to "openid email profile". Affects SSO sign-in only.', live: 'Read at SSO login', kind: 'text' },
  sso_display_name: { label: 'SSO button label', desc: 'Name shown on the login button, e.g. "Company SSO". Defaults to "SSO". Affects the login page only.', live: 'Shown on the login page', kind: 'text' },
  require_2fa: { label: 'Require two-factor auth', desc: 'Every account must enrol in two-factor auth: at next sign-in, accounts without it are walked through setup instead of being signed in. Applies at next sign-in, not to current sessions. Recovery is backup codes or an admin reset.', live: 'Enforced at sign-in', kind: 'bool' },
  otel_enabled: { label: 'OpenTelemetry trace export', desc: 'Send finished run traces as OTel spans to a collector. The collector endpoint lives in the OTEL_EXPORTER_OTLP_ENDPOINT env var only, never here, and any collector credential lives in OTEL_EXPORTER_OTLP_HEADERS. Off means runs behave exactly as before.', live: 'Exported from run finish', kind: 'bool' },
}

const SECTIONS: { title: string; desc: string; keys: string[] }[] = [
  { title: 'General', desc: 'Defaults new agents start with.', keys: ['default_provider', 'default_model'] },
  { title: 'Auth & access', desc: 'Who can sign up, visit, and stay signed in.', keys: ['registration_open', 'guest_enabled', 'gallery_public', 'password_min_length', 'session_timeout_hours', 'max_sessions_per_user', 'require_2fa'] },
  { title: 'Single sign-on', desc: 'Sign in with an external identity provider (OIDC). The client secret lives in the AGENTOS_SSO_CLIENT_SECRET env var only.', keys: ['sso_enabled', 'sso_issuer_url', 'sso_client_id', 'sso_scopes', 'sso_display_name'] },
  { title: 'Providers & BYOK', desc: 'Who may bring their own provider key.', keys: ['allow_user_provider_keys'] },
  { title: 'Storage', desc: 'Limits on what the instance stores.', keys: ['artifact_max_size_mb'] },
  { title: 'Retention', desc: 'How long operational data is kept before it is pruned.', keys: ['telemetry_retention_days', 'audit_retention_days'] },
  { title: 'Branding', desc: 'Name and tagline shown to users of this instance.', keys: ['instance_name', 'instance_tagline'] },
  { title: 'Demo & guest', desc: 'Behaviour of the public demo workspace.', keys: ['demo_enabled', 'demo_budget_monthly_usd', 'demo_budget_daily_usd', 'guest_chat_per_minute', 'guest_chat_per_hour', 'demo_reset_enabled'] },
  { title: 'Observability', desc: 'Where finished run traces go.', keys: ['otel_enabled'] },
]

const SOURCE_BADGE: Record<string, string> = {
  env: 'bg-sky-500/10 text-sky-400 border-sky-500/30',
  file: 'bg-primary-500/10 text-primary-400 border-primary-500/30',
}

/** Object storage: local disk (default) or any S3-compatible bucket
 * (AWS S3, MinIO, Cloudflare R2, Backblaze B2, Wasabi, DigitalOcean
 * Spaces). Env- or file-locked fields are read-only. The secret key is
 * never returned by the API, so the field only ever sets a new one.
 * Switching backends never moves existing files: new artifact files go
 * to the new backend, old ones stay where they are (see
 * scripts/migrate_storage.py to copy them). */
function ObjectStorageSection() {
  const qc = useQueryClient()
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [testResult, setTestResult] = useState<{ ok: boolean; backend: string; detail: string } | null>(null)

  const { data, isLoading } = useQuery({
    queryKey: keys.storageSettings,
    queryFn: fetchStorageSettingsGraphQL,
    retry: false,
  })

  useEffect(() => {
    if (data) {
      setDraft({
        provider: data.provider,
        endpoint_url: data.endpoint_url,
        bucket: data.bucket,
        region: data.region,
        access_key_id: data.access_key_id,
        addressing_style: data.addressing_style,
        key_prefix: data.key_prefix,
        secret: '',
      })
      setTestResult(null)
    }
  }, [data])

  const save = useMutation({
    mutationFn: (updates: Record<string, string>) => saveStorageSettings(updates),
    onSuccess: (saved) => {
      qc.invalidateQueries({ queryKey: keys.storageSettings })
      setDraft((d) => ({ ...d, secret: '' }))
      toast.success('Storage settings saved', `Object storage is now ${saved.provider}. New artifact files go there; existing files stay where they are.`)
    },
    onError: (err) => {
      toast.error('Save failed', apiErrorDetail(err) || 'Could not save storage settings.')
    },
  })

  const test = useMutation({
    mutationFn: () => testStorageConnection(),
    onSuccess: (result) => setTestResult(result),
    onError: (err) => setTestResult({ ok: false, backend: '', detail: apiErrorDetail(err) || 'Connection test failed.' }),
  })

  if (isLoading || !data) return null

  const locked = (key: string) => Boolean(data.locked[key])
  const set = (key: string, value: string) => setDraft((d) => ({ ...d, [key]: value }))
  const changed: Record<string, string> = {}
  for (const [key, value] of Object.entries(draft)) {
    const current = key === 'secret' ? '' : String((data as unknown as Record<string, unknown>)[key] ?? '')
    if (value !== current) changed[key] = value
  }
  const dirty = Object.keys(changed).length > 0

  const field = (key: string, label: string, desc: string, opts?: { type?: string; placeholder?: string; options?: string[] }) => (
    <div className="flex flex-col gap-3 py-4 border-b border-surface-700/20 last:border-0 min-w-0 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
      <div className="min-w-0">
        <p className="text-sm font-medium flex items-center gap-2 flex-wrap">
          <span className="min-w-0 break-words">{label}</span>
          {(data.sources[key] === 'env' || data.sources[key] === 'file') && (
            <span className={`text-[10px] px-2 py-0.5 rounded-full border whitespace-nowrap ${SOURCE_BADGE[data.sources[key]]}`}>
              {data.sources[key]}
            </span>
          )}
          {locked(key) && <span className="text-[10px] px-2 py-0.5 rounded-full border bg-red-500/10 text-red-400 border-red-500/30 whitespace-nowrap">env/file locked</span>}
        </p>
        <p className="text-xs text-surface-500 mt-0.5 break-words">{desc}</p>
      </div>
      {opts?.options ? (
        <select value={draft[key] ?? ''} disabled={locked(key)} onChange={(e) => set(key, e.target.value)} className="input-field w-full disabled:opacity-40 sm:w-48 flex-shrink-0">
          {opts.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      ) : (
        <input
          type={opts?.type ?? 'text'}
          value={draft[key] ?? ''}
          disabled={locked(key)}
          placeholder={opts?.placeholder}
          onChange={(e) => set(key, e.target.value)}
          className="input-field w-full disabled:opacity-40 sm:w-64 flex-shrink-0"
        />
      )}
    </div>
  )

  return (
    <section className="glass-panel px-6 py-2 min-w-0">
      <h2 className="font-medium pt-4 flex items-center gap-2 flex-wrap">
        Object storage
        <span className="text-[10px] px-2 py-0.5 rounded-full border bg-emerald-500/10 text-emerald-400 border-emerald-500/30 whitespace-nowrap">Live</span>
      </h2>
      <p className="text-xs text-surface-500 break-words">
        Where artifact files live. Local disk by default; pick S3 for any S3-compatible bucket
        (AWS S3, MinIO, Cloudflare R2, Backblaze B2, Wasabi, DigitalOcean Spaces).
        {data.secret_configured && <> Secret key is set ({data.secret_source}).</>}
      </p>
      {field('provider', 'Storage provider', 'local keeps files on disk; s3 uses the bucket below.', { options: ['local', 's3'] })}
      {draft.provider === 's3' && (
        <>
          {field('endpoint_url', 'S3 endpoint URL', 'Only for S3-compatible services, e.g. https://minio.example.com or https://<id>.r2.cloudflarestorage.com. Leave empty for AWS S3.', { placeholder: 'https://...' })}
          {field('bucket', 'Bucket name', 'Must already exist. AgentOS never auto-creates buckets.', { placeholder: 'agentos-files' })}
          {field('region', 'Region', 'us-east-1 is fine for MinIO/R2, which mostly ignore it.')}
          {field('access_key_id', 'Access key ID', 'S3 access key for the bucket.')}
          {field('secret', 'Secret access key', 'Stored encrypted, never shown again. Leave empty to keep the saved one.', { type: 'password', placeholder: data.secret_configured ? 'Saved - enter a new one to replace it' : 'S3 secret access key' })}
          {field('addressing_style', 'Addressing style', 'path for MinIO-style endpoints, virtual for AWS.', { options: ['auto', 'path', 'virtual'] })}
          {field('key_prefix', 'Key prefix', 'Folder inside the bucket for artifact files.')}
        </>
      )}
      <div className="flex flex-col gap-2 py-4 sm:flex-row sm:items-center sm:gap-3">
        <button onClick={() => save.mutate(changed)} disabled={!dirty || save.isPending} className="btn-primary flex items-center justify-center gap-2 disabled:opacity-50 w-full sm:w-auto">
          {save.isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={15} />}
          Save storage settings
        </button>
        <button onClick={() => test.mutate()} disabled={test.isPending} className="btn-secondary disabled:opacity-50 w-full sm:w-auto">
          {test.isPending ? 'Testing...' : 'Test connection'}
        </button>
        {testResult && (
          <span className={`text-xs break-words ${testResult.ok ? 'text-emerald-400' : 'text-red-400'}`}>
            {testResult.ok ? 'OK' : 'Failed'}: {testResult.detail}
          </span>
        )}
      </div>
      <p className="text-xs text-surface-500 pb-4">
        Switching backends never moves existing files. New artifact files go to the new backend;
        old ones keep working from where they are. To copy local files into a bucket, run
        <span className="font-mono"> scripts/migrate_storage.py</span>.
      </p>
    </section>
  )
}

function BackupSection() {
  const [status, setStatus] = useState<{
    encryption_key_fingerprint: string
    last_backup_at: string | null
    last_backup_rows: number | null
    key_recovery: string
    scheduled?: { enabled: boolean; interval_hours: number; directory: string | null; keep: number; note: string }
    last_scheduled_backup_at?: string | null
  } | null>(null)
  const [busy, setBusy] = useState('')
  const [report, setReport] = useState('')
  const [pending, setPending] = useState<unknown>(null)
  const [confirmText, setConfirmText] = useState('')
  const [mode, setMode] = useState<'merge' | 'replace'>('merge')

  useEffect(() => {
    let live = true
    Promise.resolve(api.get('/admin/backup/status'))
      .then(({ data }) => { if (live) setStatus(data) })
      .catch(() => { if (live) setStatus(null) })
    return () => { live = false }
  }, [])

  const download = async () => {
    setBusy('download')
    try {
      const { data } = await api.post('/admin/backup')
      const blob = new Blob([JSON.stringify(data)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `agentos-backup-${new Date().toISOString().slice(0, 10)}.json`
      a.click()
      URL.revokeObjectURL(url)
      toast.success('Backup downloaded. Store it away from this server.')
      const fresh = await api.get('/admin/backup/status')
      setStatus(fresh.data)
    } catch (e) {
      toast.error('Backup failed', apiErrorDetail(e) || 'Could not create the backup.')
    } finally {
      setBusy('')
    }
  }

  const onFile = async (file: File | undefined) => {
    if (!file) return
    setBusy('verify')
    setReport('')
    setPending(null)
    try {
      const parsed = JSON.parse(await file.text())
      const { data } = await api.post('/admin/backup/verify', { backup: parsed })
      if (!data.ok) {
        setReport(`This file failed verification: ${(data.problems || []).join('; ')}`)
      } else if (!data.key_matches_this_install) {
        setReport(
          `File is intact (${data.total_rows} rows) but it was made with a different ` +
          'ENCRYPTION_KEY. Set that key first, or restored secrets will not decrypt.',
        )
        setPending(parsed)
      } else {
        setReport(`Verified: ${data.total_rows} rows, key matches this install.`)
        setPending(parsed)
      }
    } catch (e) {
      setReport(apiErrorDetail(e) || 'That file could not be read as a backup.')
    } finally {
      setBusy('')
    }
  }

  const restore = async () => {
    if (!pending || confirmText !== 'RESTORE') return
    setBusy('restore')
    try {
      const { data } = await api.post('/admin/backup/restore', {
        backup: pending, mode, confirm: confirmText,
      })
      toast.success(`Restored ${data.total_rows} rows (${mode}).`)
      setPending(null)
      setConfirmText('')
      setReport('')
    } catch (e) {
      toast.error('Restore refused', apiErrorDetail(e) || 'The restore did not run.')
    } finally {
      setBusy('')
    }
  }

  return (
    <section className="glass-panel p-6 min-w-0 space-y-3">
      <h2 className="font-medium">Backup and restore</h2>
      <p className="text-sm text-surface-400 break-words">
        One checksummed file with the whole instance. Secrets stay encrypted inside it,
        so keep the file and your ENCRYPTION_KEY in different places: together they are
        the whole instance, apart neither leaks the other. Without that exact key,
        restored provider keys and secrets cannot be decrypted.
      </p>
      {status && (
        <p className="text-xs text-surface-500 break-words">
          Key fingerprint <span className="text-surface-200 font-medium">{status.encryption_key_fingerprint}</span>
          {status.last_backup_at
            ? <> · last backup {status.last_backup_at} ({status.last_backup_rows} rows)</>
            : <> · no backup taken yet</>}
        </p>
      )}
      {status?.scheduled && (
        <p className="text-xs text-surface-500 break-words" data-testid="scheduled-backup">
          {status.scheduled.enabled
            ? <>Scheduled backup every {status.scheduled.interval_hours}h to {status.scheduled.directory || 'no directory set'}, keeping {status.scheduled.keep} files.
              {status.last_scheduled_backup_at ? <> Last scheduled {status.last_scheduled_backup_at}.</> : <> None written yet.</>}</>
            : <>Scheduled backup is off. {status.scheduled.note}</>}
        </p>
      )}
      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
        <button onClick={download} disabled={busy !== ''} className="btn-primary flex items-center justify-center gap-2 disabled:opacity-50">
          <DownloadIcon size={15} /> {busy === 'download' ? 'Preparing...' : 'Download backup'}
        </button>
        <label className="btn-secondary flex items-center justify-center gap-2 cursor-pointer">
          {busy === 'verify' ? 'Verifying...' : 'Verify a backup file'}
          <input
            type="file"
            accept="application/json"
            className="hidden"
            aria-label="Verify a backup file"
            onChange={(e) => onFile(e.target.files?.[0])}
          />
        </label>
      </div>
      {report && <p className="text-sm text-surface-300 break-words" aria-live="polite">{report}</p>}
      {pending != null && (
        <div className="space-y-2">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <label className="text-sm text-surface-400">
              Mode{' '}
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as 'merge' | 'replace')}
                className="input-field w-full sm:w-auto mt-1 sm:mt-0"
                aria-label="Restore mode"
              >
                <option value="merge">Merge (upsert by id)</option>
                <option value="replace">Replace (delete current rows first)</option>
              </select>
            </label>
            <input
              value={confirmText}
              onChange={(e) => setConfirmText(e.target.value)}
              placeholder="Type RESTORE to confirm"
              aria-label="Type RESTORE to confirm"
              className="input-field flex-1 min-w-0"
            />
            <button
              onClick={restore}
              disabled={confirmText !== 'RESTORE' || busy !== ''}
              className="btn-primary disabled:opacity-50"
            >
              {busy === 'restore' ? 'Restoring...' : 'Restore backup'}
            </button>
          </div>
          <p className="text-xs text-surface-500">
            Sessions and one-time codes are never restored. Replace mode makes the
            instance match the backup.
          </p>
        </div>
      )}
    </section>
  )
}


interface AuditChainExport {
  rows?: unknown[]
  verification?: {
    ok?: boolean
    chained_rows?: number
    unchained_rows?: number
    broken?: string[]
    head_hash?: string | null
  }
}

function auditChainSummary(data: AuditChainExport): string {
  const v = data.verification ?? {}
  const rows = Array.isArray(data.rows) ? data.rows.length : 0
  const head = v.head_hash ? ` Head ${String(v.head_hash).slice(0, 12)}...` : ''
  if (v.ok) {
    return `Audit chain verified: ${v.chained_rows ?? 0} chained rows, `
      + `${v.unchained_rows ?? 0} unchained rows from before the chain, `
      + `${rows} rows in the export.${head}`
  }
  const broken = (v.broken ?? []).slice(0, 5).join(', ')
  return `Audit chain verification failed: ${v.chained_rows ?? 0} chained rows, `
    + `${v.unchained_rows ?? 0} unchained rows, broken at ${broken || 'an unknown row'}.${head}`
}

function OpsSection() {
  const [offsite, setOffsite] = useState<{ enabled: boolean; configured: boolean; bucket: string | null; last_backup_at: string | null; last_error: string | null; note: string } | null>(null)
  const [rotation, setRotation] = useState<{ encryption: { previous_configured: boolean; note: string }; jwt: { current_kid: string; previous_configured: boolean; note: string } } | null>(null)
  const [busy, setBusy] = useState('')
  const [report, setReport] = useState('')

  useEffect(() => {
    let live = true
    Promise.resolve(api.get('/admin/backup/offsite/status')).then(({ data }) => { if (live) setOffsite(data) }).catch(() => {})
    Promise.resolve(api.get('/admin/key-rotation/status')).then(({ data }) => { if (live) setRotation(data) }).catch(() => {})
    return () => { live = false }
  }, [])

  const act = async (label: string, fn: () => Promise<{ data: Record<string, unknown> }>) => {
    setBusy(label)
    setReport('')
    try {
      const { data } = await fn()
      setReport(JSON.stringify(data, null, 2).slice(0, 2000))
    } catch (e) {
      setReport(apiErrorDetail(e) || 'That did not run.')
    } finally {
      setBusy('')
    }
  }

  // Audit chain gets a readable verify summary plus a JSON
  // download (#456), not a truncated raw dump of the whole export.
  const auditChain = async (download: boolean) => {
    setBusy(download ? 'audit-export' : 'audit')
    setReport('')
    try {
      const { data } = await api.get<AuditChainExport>('/admin/audit-chain/export')
      setReport(auditChainSummary(data))
      if (download) {
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = `agentos-audit-chain-${new Date().toISOString().slice(0, 10)}.json`
        a.click()
        URL.revokeObjectURL(url)
        toast.success('Audit chain exported. Verify it offline any time.')
      }
    } catch (e) {
      setReport(apiErrorDetail(e) || 'The audit chain export did not run.')
    } finally {
      setBusy('')
    }
  }

  return (
    <section className="glass-panel p-6 min-w-0 space-y-3">
      <h2 className="font-medium">Offsite backup, key rotation, audit chain</h2>
      {offsite && (
        <p className="text-sm text-surface-400 break-words">
          Offsite backup {offsite.enabled && offsite.configured
            ? <>on, bucket <span className="text-surface-200">{offsite.bucket}</span>{offsite.last_backup_at ? <>, last {offsite.last_backup_at}</> : ', none yet'}</>
            : 'off or not configured'}. {offsite.note}
          {offsite.last_error ? <> Last error: {offsite.last_error}</> : null}
        </p>
      )}
      {rotation && (
        <p className="text-sm text-surface-400 break-words">
          Encryption previous key {rotation.encryption?.previous_configured ? 'set (rotation in flight)' : 'not set'}.
          JWT kid {rotation.jwt?.current_kid}, previous {rotation.jwt?.previous_configured ? 'set' : 'not set'}.
          {' '}{rotation.encryption?.note}
        </p>
      )}
      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
        <button className="btn-secondary" disabled={busy !== ''} onClick={() => act('offsite-run', () => api.post('/admin/backup/offsite/run'))}>
          {busy === 'offsite-run' ? 'Uploading...' : 'Run offsite backup now'}
        </button>
        <button className="btn-secondary" disabled={busy !== ''} onClick={() => act('offsite-verify', () => api.post('/admin/backup/offsite/verify', {}))}>
          Verify latest offsite backup
        </button>
        <button className="btn-secondary" disabled={busy !== ''} onClick={() => act('reencrypt-dry', () => api.post('/admin/key-rotation/reencrypt', { dry_run: true }))}>
          Re-encryption dry run
        </button>
        <button className="btn-secondary" disabled={busy !== ''} onClick={() => act('reencrypt', () => api.post('/admin/key-rotation/reencrypt', { dry_run: false }))}>
          Re-encrypt secrets now
        </button>
        <button className="btn-secondary" disabled={busy !== ''} onClick={() => void auditChain(false)}>
          {busy === 'audit' ? 'Verifying...' : 'Verify audit chain'}
        </button>
        <button className="btn-secondary" disabled={busy !== ''} onClick={() => void auditChain(true)}>
          {busy === 'audit-export' ? 'Exporting...' : 'Export audit chain'}
        </button>
      </div>
      {report && <pre className="text-xs bg-surface-900/70 border border-surface-700 rounded-lg p-3 overflow-x-auto whitespace-pre-wrap" aria-live="polite">{report}</pre>}
    </section>
  )
}

export default function AdminTab() {
  const qc = useQueryClient()
  const user = useAuthStore((s) => s.user)
  const [draft, setDraft] = useState<Record<string, string | number | boolean>>({})
  const [dirty, setDirty] = useState(false)
  const [query, setQuery] = useState('')
  const [activeSection, setActiveSection] = useState('All')

  const { data, isLoading } = useQuery({
    queryKey: keys.deploymentSettings,
    queryFn: fetchDeploymentSettings,
    retry: false,
  })

  useEffect(() => {
    if (data) {
      const initial: Record<string, string | number | boolean> = {}
      for (const [key, info] of Object.entries(data.settings)) initial[key] = info.value
      setDraft(initial)
      setDirty(false)
    }
  }, [data])

  const save = useMutation({
    mutationFn: (updates: Record<string, string | number | boolean>) => saveDeploymentSettings(updates),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.deploymentSettings })
      setDirty(false)
      toast.success('Settings saved', 'Deployment settings apply immediately, no restart needed.')
    },
    onError: (err) => {
      toast.error('Save failed', apiErrorDetail(err) || 'Could not save settings.')
    },
  })

  const doExport = async () => {
    const payload = await exportSettings()
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'agentos-config-export.json'
    a.click()
    URL.revokeObjectURL(url)
  }

  // Search + section filter: a setting matches on its label, description
  // or key. Sections with no matches are hidden; the count below the
  // search box always says how many of the 19 settings are showing.
  const visibleSections = useMemo(() => {
    const q = query.trim().toLowerCase()
    return SECTIONS.map((section) => {
      const keys = section.keys.filter((key) => {
        if (!data?.settings[key]) return false
        if (activeSection !== 'All' && section.title !== activeSection) return false
        if (!q) return true
        const meta = FIELD_LABELS[key]
        return (meta?.label ?? key).toLowerCase().includes(q)
          || (meta?.desc ?? '').toLowerCase().includes(q)
          || key.toLowerCase().includes(q)
      })
      return { ...section, keys }
    }).filter((section) => section.keys.length > 0)
  }, [data, query, activeSection])
  const visibleCount = visibleSections.reduce((n, s) => n + s.keys.length, 0)
  const totalCount = data ? Object.keys(data.settings).length : 0

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="h-8 w-64 bg-surface-800 rounded animate-pulse" />
        <div className="glass-panel p-6 animate-pulse h-64" />
      </div>
    )
  }

  if (!user?.isSuperuser) {
    return (
      <div className="glass-panel p-12 text-center">
        <SettingsIcon className="w-12 h-12 text-surface-600 mx-auto mb-3" />
        <h3 className="text-lg font-medium text-surface-400">Admin only</h3>
        <p className="text-sm text-surface-500 mt-1 mb-4">Deployment settings need an admin account.</p>
        <Link to="/dashboard" className="btn-primary">Back to dashboard</Link>
      </div>
    )
  }

  const set = (key: string, value: string | number | boolean) => {
    setDraft((d) => ({ ...d, [key]: value }))
    setDirty(true)
  }

  const renderField = (key: string, info: DeploymentSetting) => {
    const meta = FIELD_LABELS[key] ?? { label: key, desc: '', live: '', kind: 'text' as const }
    const value = draft[key] ?? info.value
    return (
      <div key={key} className="flex flex-col gap-3 py-4 border-b border-surface-700/20 last:border-0 min-w-0 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
        <div className="min-w-0">
          <p className="text-sm font-medium flex items-center gap-2 flex-wrap">
            <span className="min-w-0 break-words">{meta.label}</span>
            <span className="text-[10px] px-2 py-0.5 rounded-full border bg-emerald-500/10 text-emerald-400 border-emerald-500/30 whitespace-nowrap">Live</span>
            {(info.source === 'env' || info.source === 'file') && (
              <span className={`text-[10px] px-2 py-0.5 rounded-full border whitespace-nowrap ${SOURCE_BADGE[info.source]}`}>
                {info.source}
              </span>
            )}
            {info.locked && <span className="text-[10px] px-2 py-0.5 rounded-full border bg-red-500/10 text-red-400 border-red-500/30 whitespace-nowrap">env/file locked</span>}
          </p>
          <p className="text-xs text-surface-500 mt-0.5 break-words">{meta.desc}</p>
          {meta.live && <p className="text-[11px] text-surface-500 mt-0.5 break-words">{meta.live}</p>}
          {info.locked && <p className="text-[11px] text-red-400/80 mt-0.5">Locked by an env var or the config file - unset it there first.</p>}
        </div>
        {meta.kind === 'bool' ? (
          <button
            type="button"
            role="switch"
            aria-checked={Boolean(value)}
            aria-label={meta.label}
            disabled={info.locked}
            onClick={() => set(key, !value)}
            className="min-h-[36px] min-w-[44px] flex items-center justify-start flex-shrink-0 disabled:opacity-40"
          >
            <span className={`w-11 h-6 rounded-full transition-colors flex items-center flex-shrink-0 ${value ? 'bg-primary-500 justify-end' : 'bg-surface-700 justify-start'}`}>
              <span className="block w-5 h-5 rounded-full bg-white shadow mx-0.5" />
            </span>
          </button>
        ) : (
          <input
            type={meta.kind === 'number' ? 'number' : 'text'}
            value={String(value ?? '')}
            disabled={info.locked}
            aria-label={meta.label}
            onChange={(e) => set(key, meta.kind === 'number' ? Number(e.target.value) : e.target.value)}
            className="input-field w-full disabled:opacity-40 sm:w-48 flex-shrink-0"
          />
        )}
      </div>
    )
  }

  return (
    <div className="space-y-6 min-w-0">
      <div className="flex flex-col gap-4 min-w-0 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h2 className="text-xl font-bold">Admin Settings</h2>
          <p className="text-surface-400 text-sm mt-1 break-words">
            Mode <span className="text-surface-200 font-medium">{data?.mode}</span> ({data?.mode_source}) · auth{' '}
            <span className="text-surface-200 font-medium">{data?.auth_mode}</span> · storage{' '}
            <span className="text-surface-200 font-medium">{data?.storage_backend}</span>
            {data?.admin_email && <> · admin <span className="text-surface-200 font-medium break-all">{data.admin_email}</span></>}
          </p>
          <p className="text-xs text-surface-500 mt-1 break-words">{data?.mode_change_note}</p>
          {!data?.persistent_config && (
            <p className="text-xs text-amber-400 mt-1 break-words">
              Persistent config is off (AGENTOS_ENABLE_PERSISTENT_CONFIG=false): env vars are authoritative and edits here are NOT saved.
            </p>
          )}
        </div>
        <div className="flex flex-col gap-2 flex-shrink-0 sm:flex-row">
          <button onClick={doExport} className="btn-secondary flex items-center justify-center gap-2 w-full sm:w-auto">
            <DownloadIcon size={15} /> Export config
          </button>
          <button
            onClick={() => save.mutate(draft)}
            disabled={!dirty || save.isPending}
            className="btn-primary flex items-center justify-center gap-2 disabled:opacity-50 w-full sm:w-auto"
          >
            {save.isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={15} />}
            Save settings
          </button>
        </div>
      </div>

      <div className="space-y-3 min-w-0">
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search settings by name or description"
          aria-label="Search settings"
          className="input-field w-full"
        />
        <div className="flex flex-wrap gap-2" role="group" aria-label="Filter by section">
          {['All', ...SECTIONS.map((s) => s.title)].map((title) => (
            <button
              key={title}
              type="button"
              onClick={() => setActiveSection(title)}
              aria-pressed={activeSection === title}
              className={`px-4 py-2 rounded-xl border text-sm transition-colors ${activeSection === title ? 'bg-primary-500 text-surface-950 border-primary-500 font-medium' : 'bg-surface-900/50 text-surface-300 border-surface-700/40 hover:text-surface-100'}`}
            >
              {title}
            </button>
          ))}
        </div>
        <p className="text-xs text-surface-500" aria-live="polite">
          Showing {visibleCount} of {totalCount} settings{query ? ` for "${query}"` : ''}{activeSection !== 'All' ? ` in ${activeSection}` : ''}.
        </p>
      </div>

      {visibleSections.map((section) => (
        <section key={section.title} className="glass-panel px-6 py-2 min-w-0">
          <h2 className="font-medium pt-4">{section.title}</h2>
          <p className="text-xs text-surface-500">{section.desc}</p>
          {section.keys.map((key) => renderField(key, data!.settings[key]))}
        </section>
      ))}

      {visibleCount === 0 && (
        <section className="glass-panel p-6 text-center">
          <h2 className="font-medium">No settings match</h2>
          <p className="text-sm text-surface-500 mt-1">Try a different search, or pick another section.</p>
          <button type="button" onClick={() => { setQuery(''); setActiveSection('All') }} className="btn-secondary mt-4">
            Clear search and filters
          </button>
        </section>
      )}

      {/* Object storage is its own surface (not one of the 19 deployment
          settings), so it follows the same filter: it shows with no
          search, or when the Storage section is picked. */}
      {(!query.trim() && (activeSection === 'All' || activeSection === 'Storage')) && <ObjectStorageSection />}

      {!query.trim() && activeSection === 'All' && <><HostedCapsSection /><BackupSection /><OpsSection /></>}

      {/* Single sign-on and two-factor auth are live: SSO is configured
          in the section above (client secret stays env-only), and 2FA
          enrolment lives on each user's Settings page, Security tab. Admins can require
          2FA for everyone with the toggle in Auth & access, and reset
          2FA for a locked-out user from the users list. */}
      <section className="glass-panel p-6 min-w-0">
        <h2 className="font-medium flex items-center gap-2 flex-wrap">
          Single sign-on &amp; two-factor auth
          <span className="text-[10px] px-2 py-0.5 rounded-full border bg-emerald-500/10 text-emerald-400 border-emerald-500/30 whitespace-nowrap">Live</span>
        </h2>
        <p className="text-sm text-surface-400 mt-2 break-words">
          Single sign-on (generic OIDC) is configured in the section above. The client secret is set with the
          AGENTOS_SSO_CLIENT_SECRET env var only: it is never stored in the database and never shown here.
          Two-factor auth (TOTP) is enrolled per user in Settings, Security tab, with backup codes as the recovery
          path. Turn on &quot;Require two-factor auth&quot; in Auth &amp; access to make every account enrol at
          next sign-in.
        </p>
      </section>

      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <button
          onClick={() => save.mutate(draft)}
          disabled={!dirty || save.isPending}
          className="btn-primary flex items-center justify-center gap-2 disabled:opacity-50 w-full sm:w-auto"
        >
          {save.isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={15} />}
          Save settings
        </button>
        {dirty && <span className="text-xs text-surface-500">Unsaved changes - apply immediately, no restart.</span>}
      </div>

      {data?.audit && data.audit.length > 0 && (
        <section className="glass-panel p-6 min-w-0">
          <h2 className="microlabel mb-4">Recent admin actions</h2>
          <div className="space-y-2">
            {data.audit.map((row, i) => (
              <div key={i} className="flex flex-col gap-0.5 text-sm min-w-0 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
                <span className="text-surface-300 break-words min-w-0">{row.action}</span>
                <span className="text-surface-500 text-xs break-words min-w-0 sm:text-right sm:flex-shrink-0">{row.actor} · {row.at}</span>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
