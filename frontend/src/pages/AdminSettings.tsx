import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { fetchDeploymentSettings, saveDeploymentSettings, exportSettings, type DeploymentSetting } from '@/services/demo'
import { fetchStorageSettings, saveStorageSettings, testStorageConnection } from '@/services/storage'
import { useAuthStore } from '@/stores/authStore'
import { SettingsIcon, DownloadIcon, CheckIcon } from '@/components/Icons'
import { toast } from '@/components/Toast'
import { apiErrorDetail } from '../utils/apiError'

/** Admin Settings UI: deployment posture, editable live.
 *
 * Every setting shows its source badge (env / file / saved / default) and
 * its locked state: env- or file-locked fields are read-only and say so.
 * Changes apply immediately, no restart, no file edit (LibreChat /
 * Open WebUI pattern). Secrets never appear here - keys live in env only.
 * SSO and 2FA are not implemented in this build: the section below says
 * so plainly instead of showing fake controls.
 */
const FIELD_LABELS: Record<string, { label: string; desc: string; kind: 'bool' | 'text' | 'number' }> = {
  guest_enabled: { label: 'Guest access', desc: 'Visitors browse the demo workspace without an account', kind: 'bool' },
  demo_enabled: { label: 'Demo mode', desc: 'Seed the demo workspace; guests can chat with demo agents', kind: 'bool' },
  registration_open: { label: 'Registration open', desc: 'Anyone can create an account', kind: 'bool' },
  gallery_public: { label: 'Gallery public', desc: 'Published agents visible without signing in', kind: 'bool' },
  default_provider: { label: 'Default provider', desc: 'Provider new agents use by default', kind: 'text' },
  default_model: { label: 'Default model', desc: 'Model new agents use by default', kind: 'text' },
  demo_budget_monthly_usd: { label: 'Demo budget / month (USD)', desc: 'Cap for the demo workspace', kind: 'number' },
  demo_budget_daily_usd: { label: 'Demo budget / day (USD)', desc: 'Cap for the demo workspace', kind: 'number' },
  guest_chat_per_minute: { label: 'Guest chat / minute', desc: 'Per-visitor cap for demo chat', kind: 'number' },
  guest_chat_per_hour: { label: 'Guest chat / hour', desc: 'Per-visitor cap for demo chat', kind: 'number' },
  password_min_length: { label: 'Minimum password length', desc: 'Shortest password accepted at registration', kind: 'number' },
  session_timeout_hours: { label: 'Session timeout (hours)', desc: 'How long a sign-in stays valid before re-auth', kind: 'number' },
  allow_user_provider_keys: { label: 'Allow users to add their own provider keys', desc: 'BYOK: signed-in users can store a key for their own calls', kind: 'bool' },
  artifact_max_size_mb: { label: 'Artifact max size (MB)', desc: 'Largest artifact content the instance accepts', kind: 'number' },
  telemetry_retention_days: { label: 'Telemetry retention (days)', desc: 'How long execution telemetry is kept', kind: 'number' },
  audit_retention_days: { label: 'Audit log retention (days)', desc: 'How long admin audit entries are kept', kind: 'number' },
  instance_name: { label: 'Instance name', desc: 'Shown in the header and on the login page', kind: 'text' },
  instance_tagline: { label: 'Instance tagline', desc: 'Short line under the instance name, if any', kind: 'text' },
  demo_reset_enabled: { label: 'Demo workspace resets', desc: 'Reset the demo workspace on schedule, wiping guest data', kind: 'bool' },
}

// New sections, rendered below the original settings list. The original
// 10 fields above are untouched: same order, same controls.
const ORIGINAL_KEYS = [
  'guest_enabled', 'demo_enabled', 'registration_open', 'gallery_public',
  'default_provider', 'default_model', 'demo_budget_monthly_usd', 'demo_budget_daily_usd',
  'guest_chat_per_minute', 'guest_chat_per_hour',
]

const SECTIONS: { title: string; desc: string; keys: string[] }[] = [
  { title: 'Auth & registration', desc: 'Sign-in rules. Registration open/closed lives in the list above.', keys: ['password_min_length', 'session_timeout_hours'] },
  { title: 'Providers / BYOK defaults', desc: 'Who may bring their own provider key. Defaults live in the list above.', keys: ['allow_user_provider_keys'] },
  { title: 'Storage', desc: 'Limits on what the instance stores.', keys: ['artifact_max_size_mb'] },
  { title: 'Retention', desc: 'How long operational data is kept before it is pruned.', keys: ['telemetry_retention_days', 'audit_retention_days'] },
  { title: 'Branding', desc: 'Name and tagline shown to users of this instance.', keys: ['instance_name', 'instance_tagline'] },
  { title: 'Demo / guest', desc: 'Behaviour of the public demo workspace.', keys: ['demo_reset_enabled'] },
]

const SOURCE_BADGE: Record<string, string> = {
  env: 'bg-sky-500/10 text-sky-400 border-sky-500/30',
  file: 'bg-primary-500/10 text-primary-400 border-primary-500/30',
  saved: 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30',
  default: 'bg-surface-700/40 text-surface-400 border-surface-600/30',
  'local-mode': 'bg-amber-500/10 text-amber-400 border-amber-500/30',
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
    queryKey: ['storage-settings'],
    queryFn: fetchStorageSettings,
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
      qc.invalidateQueries({ queryKey: ['storage-settings'] })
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
    <div className="flex items-center justify-between gap-4 py-4 border-b border-surface-700/20 last:border-0">
      <div className="min-w-0">
        <p className="text-sm font-medium flex items-center gap-2 flex-wrap">
          {label}
          <span className={`text-[10px] px-2 py-0.5 rounded-full border ${SOURCE_BADGE[data.sources[key] ?? 'default']}`}>
            {data.sources[key] ?? 'default'}
          </span>
          {locked(key) && <span className="text-[10px] px-2 py-0.5 rounded-full border bg-red-500/10 text-red-400 border-red-500/30">env/file locked</span>}
        </p>
        <p className="text-xs text-surface-500 mt-0.5">{desc}</p>
      </div>
      {opts?.options ? (
        <select value={draft[key] ?? ''} disabled={locked(key)} onChange={(e) => set(key, e.target.value)} className="input-field w-48 disabled:opacity-40">
          {opts.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      ) : (
        <input
          type={opts?.type ?? 'text'}
          value={draft[key] ?? ''}
          disabled={locked(key)}
          placeholder={opts?.placeholder}
          onChange={(e) => set(key, e.target.value)}
          className="input-field w-64 disabled:opacity-40"
        />
      )}
    </div>
  )

  return (
    <section className="glass-panel px-6 py-2">
      <h2 className="font-medium pt-4">Object storage</h2>
      <p className="text-xs text-surface-500">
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
      <div className="flex items-center gap-3 py-4">
        <button onClick={() => save.mutate(changed)} disabled={!dirty || save.isPending} className="btn-primary flex items-center gap-2 disabled:opacity-50">
          {save.isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={15} />}
          Save storage settings
        </button>
        <button onClick={() => test.mutate()} disabled={test.isPending} className="btn-secondary disabled:opacity-50">
          {test.isPending ? 'Testing...' : 'Test connection'}
        </button>
        {testResult && (
          <span className={`text-xs ${testResult.ok ? 'text-emerald-400' : 'text-red-400'}`}>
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

export default function AdminSettings() {
  const qc = useQueryClient()
  const user = useAuthStore((s) => s.user)
  const [draft, setDraft] = useState<Record<string, string | number | boolean>>({})
  const [dirty, setDirty] = useState(false)

  const { data, isLoading } = useQuery({
    queryKey: ['deployment-settings'],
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
      qc.invalidateQueries({ queryKey: ['deployment-settings'] })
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
    const meta = FIELD_LABELS[key] ?? { label: key, desc: '', kind: 'text' as const }
    const value = draft[key] ?? info.value
    return (
      <div key={key} className="flex items-center justify-between gap-4 py-4 border-b border-surface-700/20 last:border-0">
        <div className="min-w-0">
          <p className="text-sm font-medium flex items-center gap-2 flex-wrap">
            {meta.label}
            <span className={`text-[10px] px-2 py-0.5 rounded-full border ${SOURCE_BADGE[info.source] ?? SOURCE_BADGE.default}`}>
              {info.source}
            </span>
            {info.locked && <span className="text-[10px] px-2 py-0.5 rounded-full border bg-red-500/10 text-red-400 border-red-500/30">env/file locked</span>}
          </p>
          <p className="text-xs text-surface-500 mt-0.5">{meta.desc}</p>
          {info.locked && <p className="text-[11px] text-red-400/80 mt-0.5">Locked by an env var or the config file - unset it there first.</p>}
        </div>
        {meta.kind === 'bool' ? (
          <button
            type="button"
            role="switch"
            aria-checked={Boolean(value)}
            disabled={info.locked}
            onClick={() => set(key, !value)}
            className={`w-10 h-6 rounded-full transition-colors flex-shrink-0 disabled:opacity-40 ${value ? 'bg-primary-500' : 'bg-surface-700'}`}
          >
            <span className={`block w-5 h-5 rounded-full bg-white shadow transition-transform mt-0.5 ${value ? 'translate-x-[18px]' : 'translate-x-0.5'}`} />
          </button>
        ) : (
          <input
            type={meta.kind === 'number' ? 'number' : 'text'}
            value={String(value ?? '')}
            disabled={info.locked}
            onChange={(e) => set(key, meta.kind === 'number' ? Number(e.target.value) : e.target.value)}
            className="input-field w-48 disabled:opacity-40"
          />
        )}
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold">Admin Settings</h1>
          <p className="text-surface-400 text-sm mt-1">
            Mode <span className="text-surface-200 font-medium">{data?.mode}</span> ({data?.mode_source}) · auth{' '}
            <span className="text-surface-200 font-medium">{data?.auth_mode}</span> · storage{' '}
            <span className="text-surface-200 font-medium">{data?.storage_backend}</span>
            {data?.admin_email && <> · admin <span className="text-surface-200 font-medium">{data.admin_email}</span></>}
          </p>
          <p className="text-xs text-surface-500 mt-1">{data?.mode_change_note}</p>
          {!data?.persistent_config && (
            <p className="text-xs text-amber-400 mt-1">
              Persistent config is off (AGENTOS_ENABLE_PERSISTENT_CONFIG=false): env vars are authoritative and edits here are NOT saved.
            </p>
          )}
        </div>
        <button onClick={doExport} className="btn-secondary flex items-center gap-2 flex-shrink-0">
          <DownloadIcon size={15} />
          Export config
        </button>
      </div>

      <section className="glass-panel px-6 py-2">
        {data && Object.entries(data.settings).filter(([key]) => ORIGINAL_KEYS.includes(key)).map(([key, info]) => renderField(key, info))}
      </section>

      {SECTIONS.map((section) => {
        const rows = data ? section.keys.filter((key) => data.settings[key]) : []
        if (rows.length === 0) return null
        return (
          <section key={section.title} className="glass-panel px-6 py-2">
            <h2 className="font-medium pt-4">{section.title}</h2>
            <p className="text-xs text-surface-500">{section.desc}</p>
            {rows.map((key) => renderField(key, data!.settings[key]))}
          </section>
        )
      })}

      <ObjectStorageSection />

      {/* SSO / 2FA are not implemented in this build. This is a plain
          notice, not a control: there is nothing to toggle yet. */}
      <section className="glass-panel p-6">
        <h2 className="font-medium">SSO / 2FA - not available in this build</h2>
        <p className="text-sm text-surface-400 mt-2">
          Single sign-on (OIDC/SAML) and two-factor authentication are not implemented yet. The server refuses to
          start with SSO enabled, and there is no 2FA enrolment anywhere in the app. Sign-in today is email/password
          and Google only. This section will gain real controls when SSO/2FA land.
        </p>
      </section>

      <div className="flex items-center gap-3">
        <button
          onClick={() => save.mutate(draft)}
          disabled={!dirty || save.isPending}
          className="btn-primary flex items-center gap-2 disabled:opacity-50"
        >
          {save.isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={15} />}
          Save settings
        </button>
        {dirty && <span className="text-xs text-surface-500">Unsaved changes - apply immediately, no restart.</span>}
      </div>

      {data?.audit && data.audit.length > 0 && (
        <section className="glass-panel p-6">
          <h2 className="microlabel mb-4">Recent admin actions</h2>
          <div className="space-y-2">
            {data.audit.map((row, i) => (
              <div key={i} className="flex items-center justify-between gap-4 text-sm">
                <span className="text-surface-300">{row.action}</span>
                <span className="text-surface-500 text-xs">{row.actor} · {row.at}</span>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
