import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { fetchDeploymentSettings, saveDeploymentSettings, exportSettings, type DeploymentSetting } from '@/services/demo'
import { useAuthStore } from '@/stores/authStore'
import { SettingsIcon, DownloadIcon, CheckIcon } from '@/components/Icons'
import { toast } from '@/components/Toast'
import { apiErrorDetail } from '../utils/apiError'

/** Admin Settings UI (skeleton): deployment posture, editable live.
 *
 * Every setting shows its source badge (env / file / saved / default) and
 * its locked state: env- or file-locked fields are read-only and say so.
 * Changes apply immediately, no restart, no file edit (LibreChat /
 * Open WebUI pattern). Secrets never appear here - keys live in env only.
 * Full sections (Auth & SSO, Providers/BYOK, Storage, Retention, Branding,
 * per-workspace overrides) land in a follow-up PR.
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
}

const SOURCE_BADGE: Record<string, string> = {
  env: 'bg-sky-500/10 text-sky-400 border-sky-500/30',
  file: 'bg-primary-500/10 text-primary-400 border-primary-500/30',
  saved: 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30',
  default: 'bg-surface-700/40 text-surface-400 border-surface-600/30',
  'local-mode': 'bg-amber-500/10 text-amber-400 border-amber-500/30',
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
        {data && Object.entries(data.settings).map(([key, info]) => renderField(key, info))}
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
