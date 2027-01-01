import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchHostedCaps, saveHostedCaps } from '@/services/hosted'
import { toast } from '@/stores/toastStore'
import { apiErrorDetail } from '@/utils/apiError'
import { keys } from '@/api/keys'

/** Hosted free tier caps: the operator's switches and limits for
 * free credits on the platform key. Everything here applies live,
 * no restart. Switches start off: with free credits off, hosted
 * caps do not bind anyone and the demo behaves as before. BYOK runs
 * always bypass these caps. No tool is locked by a cap, only volume
 * is limited. */
const SWITCH_LABELS: Record<string, { label: string; desc: string }> = {
  hosted_signup_enabled: {
    label: 'Hosted signup',
    desc: 'Allow public signup for the hosted free tier. Off keeps registration as it is today.',
  },
  free_credits_enabled: {
    label: 'Free credits',
    desc: 'Platform-key runs reserve against the caps below. Off means no hosted cap binds anyone.',
  },
  kill_switch: {
    label: 'Kill switch',
    desc: 'Pause free-credit runs immediately. BYOK runs keep working.',
  },
  waitlist_enabled: {
    label: 'Waitlist',
    desc: 'New signups join a waitlist instead of getting a workspace right away.',
  },
}

const GLOBAL_LABELS: Record<string, string> = {
  monthly_spend_usd: 'Global platform spend / month (USD)',
  signups_per_day: 'Signups / day',
}

const PLAN_LABELS: Record<string, string> = {
  monthly_spend_usd: 'Free credits / month (USD)',
  daily_spend_usd: 'Free credits / day (USD)',
  runs_per_day: 'Runs / day',
  runs_per_month: 'Runs / month',
  concurrent_runs: 'Concurrent runs',
  agents: 'Agents',
  teams: 'Teams',
  orchestrators: 'Orchestrators',
  workflows: 'Workflows',
  prompts: 'Prompts',
  tools: 'Tools',
  knowledge_collections: 'Knowledge collections',
  knowledge_mb: 'Knowledge (MB)',
  storage_mb: 'Storage (MB)',
  members: 'Members',
  pending_invites: 'Pending invites',
  api_keys: 'API keys',
  mcp_servers: 'MCP servers',
  connectors: 'Connectors',
  schedules: 'Schedules',
  schedule_min_interval_hours: 'Schedule minimum interval (hours)',
  retention_days: 'Retention (days)',
  web_search_per_day: 'Web searches / day',
  web_extract_per_day: 'Web extracts / day',
  github_search_per_day: 'GitHub searches / day',
  email_sends_per_day: 'Email sends / day',
  slack_sends_per_day: 'Slack sends / day',
  python_runs_per_day: 'Python runs / day',
  http_calls_per_day: 'HTTP tool calls / day',
  mcp_calls_per_day: 'MCP calls / day',
  connector_calls_per_day: 'Connector calls / day',
  utility_calls_per_day: 'Utility tool calls / day',
}

export default function HostedCapsSection() {
  const qc = useQueryClient()
  const [switches, setSwitches] = useState<Record<string, boolean>>({})
  const [globalCaps, setGlobalCaps] = useState<Record<string, string>>({})
  const [planCaps, setPlanCaps] = useState<Record<string, string>>({})
  const [overrideUser, setOverrideUser] = useState('')
  const [overrideMonthly, setOverrideMonthly] = useState('')
  const [dirty, setDirty] = useState(false)

  const { data, isLoading, isError, error } = useQuery({
    queryKey: keys.hostedCaps,
    queryFn: fetchHostedCaps,
    retry: false,
  })

  useEffect(() => {
    if (data) {
      setSwitches(data.switches ?? {})
      setGlobalCaps(Object.fromEntries(Object.entries(data.global_caps ?? {}).map(([k, v]) => [k, String(v)])))
      setPlanCaps(Object.fromEntries(Object.entries(data.plan_caps ?? {}).map(([k, v]) => [k, String(v)])))
      setDirty(false)
    }
  }, [data])

  const save = useMutation({
    mutationFn: saveHostedCaps,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.hostedCaps })
      setDirty(false)
      toast.success('Hosted caps saved', 'Caps and switches apply immediately, no restart needed.')
    },
    onError: (err) => {
      toast.error('Save failed', apiErrorDetail(err) || 'Could not save hosted caps.')
    },
  })

  const numbers = (draft: Record<string, string>) =>
    Object.fromEntries(Object.entries(draft).map(([k, v]) => [k, Number(v)]))

  const doSave = () => {
    const patch: Parameters<typeof saveHostedCaps>[0] = {
      switches,
      global_caps: numbers(globalCaps),
      plan_caps: numbers(planCaps),
    }
    if (overrideUser.trim() && overrideMonthly.trim()) {
      patch.user_overrides = {
        [overrideUser.trim()]: { monthly_spend_usd: Number(overrideMonthly) },
      }
    }
    save.mutate(patch)
  }

  if (isLoading) {
    return <section className="glass-panel p-6 animate-pulse h-48" aria-label="Hosted free tier caps loading" />
  }
  // Outside demo/hosted mode the hosted tier does not exist and the
  // API answers 404: show nothing on personal or self-host installs.
  const status = (error as { response?: { status?: number } } | null)?.response?.status
  if (isError && status === 404) return null
  if (isError || !data) {
    return (
      <section className="glass-panel p-6 min-w-0">
        <h2 className="font-medium">Hosted free tier caps</h2>
        <p className="text-sm text-surface-500 mt-1">Could not load hosted caps. Only a superuser can see or edit them.</p>
      </section>
    )
  }

  const numberField = (
    label: string,
    value: string,
    onChange: (v: string) => void,
  ) => (
    <label key={label} className="flex flex-col gap-1 min-w-0">
      <span className="text-xs text-surface-400 break-words">{label}</span>
      <input
        type="number"
        min="0"
        step="any"
        value={value}
        aria-label={label}
        onChange={(e) => { onChange(e.target.value); setDirty(true) }}
        className="input-field w-full"
      />
    </label>
  )

  return (
    <section className="glass-panel px-6 py-4 min-w-0" aria-label="Hosted free tier caps">
      <h2 className="font-medium">Hosted free tier caps</h2>
      <p className="text-xs text-surface-500 mt-1 break-words">
        Operator caps for free credits on the platform key. Platform spend this month:{' '}
        ${(data.global_usage?.spent_usd ?? 0).toFixed(4)} of ${data.global_usage?.cap_usd ?? 0} cap,
        resets {data.global_usage?.resets_at ?? 'next month'}. BYOK runs bypass these caps. No tool is
        locked, only volume is capped.
      </p>
      {data.readiness && (
        <p className="text-xs text-surface-500 mt-1 break-words">
          Readiness: storage {data.readiness.persistent_storage ? 'persistent' : `not persistent (${data.readiness.storage_backend})`},
          email sender {data.readiness.email_sender ? 'ready' : 'missing'},
          captcha {data.readiness.turnstile ? 'ready' : 'missing'},
          Google sign-in {data.readiness.google_signin ? 'ready' : 'not configured'}.
          Signup and credits stay off until their readiness passes.
        </p>
      )}

      <div className="mt-2">
        {Object.entries(SWITCH_LABELS).map(([key, meta]) => (
          <div key={key} className="flex flex-col gap-2 py-3 border-b border-surface-700/20 last:border-0 min-w-0 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
            <div className="min-w-0">
              <p className="text-sm font-medium">{meta.label}</p>
              <p className="text-xs text-surface-500 mt-0.5 break-words">{meta.desc}</p>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={Boolean(switches[key])}
              aria-label={meta.label}
              onClick={() => { setSwitches((s) => ({ ...s, [key]: !s[key] })); setDirty(true) }}
              className="min-h-[36px] min-w-[44px] flex items-center justify-start flex-shrink-0"
            >
              <span className={`w-11 h-6 rounded-full transition-colors flex items-center flex-shrink-0 ${switches[key] ? 'bg-primary-500 justify-end' : 'bg-surface-700 justify-start'}`}>
                <span className="block w-5 h-5 rounded-full bg-white shadow mx-0.5" />
              </span>
            </button>
          </div>
        ))}
      </div>

      <h3 className="text-sm font-medium mt-4">Global caps</h3>
      <div className="grid grid-cols-1 gap-3 mt-2 sm:grid-cols-2">
        {Object.entries(GLOBAL_LABELS).map(([key, label]) =>
          numberField(label, globalCaps[key] ?? '', (v) =>
            setGlobalCaps((d) => ({ ...d, [key]: v })),
          ),
        )}
      </div>

      <h3 className="text-sm font-medium mt-4">Free plan caps (per user)</h3>
      <div className="grid grid-cols-1 gap-3 mt-2 sm:grid-cols-2 lg:grid-cols-3">
        {Object.entries(PLAN_LABELS).map(([key, label]) =>
          numberField(label, planCaps[key] ?? '', (v) =>
            setPlanCaps((d) => ({ ...d, [key]: v })),
          ),
        )}
      </div>

      <h3 className="text-sm font-medium mt-4">Per-user override</h3>
      <p className="text-xs text-surface-500 mt-1 break-words">
        Give one user a different monthly free-credit cap. Leave blank for none.
        {Object.keys(data.user_overrides ?? {}).length > 0 && (
          <> Current overrides: {Object.entries(data.user_overrides ?? {})
            .map(([user, caps]) => `${user} $${caps.monthly_spend_usd ?? 'plan'}/month`)
            .join(', ')}.</>
        )}
      </p>
      <div className="grid grid-cols-1 gap-3 mt-2 sm:grid-cols-2">
        <label className="flex flex-col gap-1 min-w-0">
          <span className="text-xs text-surface-400">User id</span>
          <input
            type="text"
            value={overrideUser}
            aria-label="Override user id"
            onChange={(e) => { setOverrideUser(e.target.value); setDirty(true) }}
            className="input-field w-full"
          />
        </label>
        {numberField('Override free credits / month (USD)', overrideMonthly, setOverrideMonthly)}
      </div>

      <div className="flex flex-col gap-3 mt-4 sm:flex-row sm:items-center">
        <button
          onClick={doSave}
          disabled={!dirty || save.isPending}
          className="btn-primary flex items-center justify-center gap-2 disabled:opacity-50 w-full sm:w-auto"
        >
          {save.isPending ? 'Saving...' : 'Save hosted caps'}
        </button>
        {dirty && <span className="text-xs text-surface-500">Unsaved changes - apply immediately, no restart.</span>}
      </div>
    </section>
  )
}
