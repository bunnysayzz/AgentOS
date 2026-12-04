import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { fetchSetupStatus, runSetup } from '@/services/demo'
import { LogoIcon, RocketIcon, UsersIcon, GlobeIcon, CheckIcon } from '@/components/Icons'
import { apiErrorDetail } from '../utils/apiError'

/** First-run setup (single page).
 *
 * This is the skeleton of the 7-step wizard from the dynamic-config
 * research (mode -> admin -> auth -> storage -> providers -> workspace ->
 * review): it collects the same choices - mode, admin email, toggles,
 * provider defaults, budget caps - in one form, gated by the setup token
 * from the server startup logs (or AGENTOS_SETUP_TOKEN /
 * AGENTOS_INIT_PASSWORD). The full stepped wizard, provider
 * test-connection and per-workspace overrides land in a follow-up PR.
 * Firebase owns the account, so setup only nominates the admin email:
 * the admin is promoted on first sign-in of that email.
 */
const MODES = [
  {
    id: 'local',
    label: 'Local',
    desc: 'Single user, this machine. No login, SQLite.',
    hint: 'Needs a restart with AGENTOS_MODE=local - this choice is saved and activates on restart.',
  },
  {
    id: 'server',
    label: 'Server',
    desc: 'Multi-user, team. Accounts, signup control, admin.',
    hint: 'The safe default for anything reachable on a network.',
  },
  {
    id: 'demo',
    label: 'Demo',
    desc: 'Seeded demo workspace, guests can browse and chat.',
    hint: 'Resettable by design. Demo data never leaks into server mode.',
  },
]

export default function Setup() {
  const { data: status, isLoading } = useQuery({
    queryKey: ['setup-status'],
    queryFn: fetchSetupStatus,
    staleTime: 10_000,
    retry: false,
  })
  const [mode, setMode] = useState('server')
  const [adminEmail, setAdminEmail] = useState('')
  const [adminName, setAdminName] = useState('')
  const [token, setToken] = useState('')
  const [guestEnabled, setGuestEnabled] = useState(true)
  const [demoEnabled, setDemoEnabled] = useState(true)
  const [registrationOpen, setRegistrationOpen] = useState(false)
  const [galleryPublic, setGalleryPublic] = useState(true)
  const [defaultProvider, setDefaultProvider] = useState('')
  const [defaultModel, setDefaultModel] = useState('')
  const [budgetMonthly, setBudgetMonthly] = useState('25')
  const [budgetDaily, setBudgetDaily] = useState('5')
  const [chatPerMinute, setChatPerMinute] = useState('5')
  const [chatPerHour, setChatPerHour] = useState('20')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [done, setDone] = useState<{ admin_email: string; claimed: boolean; message: string } | null>(null)

  const submit = async () => {
    setError('')
    if (!adminEmail.includes('@')) {
      setError('Enter the admin email address.')
      return
    }
    if (!token.trim()) {
      setError('Enter the setup token from the server startup logs (or set AGENTOS_SETUP_TOKEN).')
      return
    }
    setSaving(true)
    try {
      const res = await runSetup({
        admin_email: adminEmail,
        admin_name: adminName || undefined,
        mode,
        setup_token: token.trim(),
        settings: {
          guest_enabled: guestEnabled,
          demo_enabled: demoEnabled,
          registration_open: registrationOpen,
          gallery_public: galleryPublic,
          ...(defaultProvider ? { default_provider: defaultProvider } : {}),
          ...(defaultModel ? { default_model: defaultModel } : {}),
          demo_budget_monthly_usd: Number(budgetMonthly) || 25,
          demo_budget_daily_usd: Number(budgetDaily) || 5,
          guest_chat_per_minute: Number(chatPerMinute) || 5,
          guest_chat_per_hour: Number(chatPerHour) || 20,
        },
      })
      setDone(res)
    } catch (err: unknown) {
      setError(apiErrorDetail(err) || 'Setup failed. Check the token and try again.')
    } finally {
      setSaving(false)
    }
  }

  if (isLoading) {
    // A lone spinner on the near-black background read as a black screen;
    // label it so the wait is legible.
    return (
      <div className="min-h-screen flex flex-col items-center justify-center gap-4 bg-surface-950">
        <LogoIcon size={32} />
        <div className="flex items-center gap-3 text-surface-400">
          <div className="w-5 h-5 border-2 border-primary-500 border-t-transparent rounded-full animate-spin" />
          <span className="text-sm">Loading setup…</span>
        </div>
      </div>
    )
  }

  if (!status?.setup_available) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface-950 p-4">
        <div className="glass-panel p-8 max-w-md text-center">
          <LogoIcon size={32} className="mx-auto mb-4" />
          <h1 className="text-xl font-semibold">Setup is already complete</h1>
          <p className="text-surface-400 text-sm mt-2">
            This instance already has an admin. Change deployment settings in the Admin UI instead.
          </p>
          <Link to="/dashboard" className="btn-primary inline-flex mt-6">Go to dashboard</Link>
        </div>
      </div>
    )
  }

  if (done) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface-950 p-4">
        <div className="glass-panel p-8 max-w-md text-center">
          <CheckIcon size={32} className="mx-auto mb-4 text-emerald-400" />
          <h1 className="text-xl font-semibold">Setup complete</h1>
          <p className="text-surface-400 text-sm mt-2">{done.message}</p>
          {!done.claimed && (
            <p className="text-surface-400 text-sm mt-2">
              Sign in with <span className="text-surface-200 font-medium">{done.admin_email}</span> to claim admin.
            </p>
          )}
          <Link to="/login" className="btn-primary inline-flex mt-6">Sign in</Link>
        </div>
      </div>
    )
  }

  const toggle = (value: boolean, set: (v: boolean) => void) => (
    <button
      type="button"
      role="switch"
      aria-checked={value}
      onClick={() => set(!value)}
      className={`w-10 h-6 rounded-full transition-colors flex-shrink-0 ${value ? 'bg-primary-500' : 'bg-surface-700'}`}
    >
      <span className={`block w-5 h-5 rounded-full bg-white shadow transition-transform mt-0.5 ${value ? 'translate-x-[18px]' : 'translate-x-0.5'}`} />
    </button>
  )

  return (
    <div className="min-h-screen bg-surface-950 py-10 px-4">
      <div className="max-w-2xl mx-auto space-y-6">
        <div className="text-center">
          <LogoIcon size={36} className="mx-auto mb-4" />
          <p className="microlabel mb-2">AgentOS Studio · first-run setup</p>
          <h1 className="text-3xl font-semibold tracking-tight">Set up this instance</h1>
          <p className="text-surface-400 text-sm mt-2">
            Pick how this install should behave. Everything here can be changed later in the Admin UI - nothing is
            baked in.
          </p>
        </div>

        {status?.setup_required && (
          <div className="px-4 py-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-amber-300 text-sm">
            This server is in first-admin mode: setup must finish before the app serves anything else.
          </div>
        )}
        {error && (
          <div className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">{error}</div>
        )}

        {/* Step 1 - Mode */}
        <section className="glass-panel p-6">
          <h2 className="font-medium flex items-center gap-2"><RocketIcon size={16} className="text-primary-400" />1 · Mode</h2>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mt-4">
            {MODES.map((m) => (
              <button
                key={m.id}
                type="button"
                onClick={() => setMode(m.id)}
                className={`text-left rounded-xl border p-4 transition-all ${mode === m.id ? 'border-primary-500/50 bg-primary-500/10' : 'border-surface-700/40 bg-surface-800/50 hover:border-surface-600/50'}`}
              >
                <p className="font-medium text-sm">{m.label}</p>
                <p className="text-xs text-surface-400 mt-1">{m.desc}</p>
                <p className="text-[11px] text-surface-500 mt-2">{m.hint}</p>
              </button>
            ))}
          </div>
        </section>

        {/* Step 2 - Admin */}
        <section className="glass-panel p-6">
          <h2 className="font-medium flex items-center gap-2"><UsersIcon size={16} className="text-primary-400" />2 · Admin account</h2>
          <p className="text-xs text-surface-500 mt-1">
            The admin email is nominated here; the password lives in Firebase. Sign in with this email to claim admin.
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mt-4">
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Admin email</label>
              <input type="email" value={adminEmail} onChange={(e) => setAdminEmail(e.target.value)} placeholder="you@example.com" className="input-field" />
            </div>
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Admin name (optional)</label>
              <input type="text" value={adminName} onChange={(e) => setAdminName(e.target.value)} placeholder="Admin" className="input-field" />
            </div>
          </div>
          <div className="mt-4">
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Setup token</label>
            <input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="From the server startup logs"
              className="input-field"
              autoComplete="off"
            />
            <p className="text-[11px] text-surface-500 mt-1.5">
              Generated on first boot and printed in the logs - or set AGENTOS_SETUP_TOKEN / AGENTOS_INIT_PASSWORD.
            </p>
          </div>
        </section>

        {/* Step 3 - Access */}
        <section className="glass-panel p-6">
          <h2 className="font-medium flex items-center gap-2"><GlobeIcon size={16} className="text-primary-400" />3 · Access &amp; demo</h2>
          <div className="space-y-4 mt-4">
            {[
              { label: 'Guest access', desc: 'Visitors can browse the demo workspace without an account', value: guestEnabled, set: setGuestEnabled },
              { label: 'Demo mode', desc: 'Seed the demo workspace and let guests chat with demo agents', value: demoEnabled, set: setDemoEnabled },
              { label: 'Registration open', desc: 'Anyone can create an account (server mode default: closed)', value: registrationOpen, set: setRegistrationOpen },
              { label: 'Gallery public', desc: 'Published agents are visible without signing in', value: galleryPublic, set: setGalleryPublic },
            ].map((row) => (
              <div key={row.label} className="flex items-center justify-between gap-4">
                <div>
                  <p className="text-sm font-medium">{row.label}</p>
                  <p className="text-xs text-surface-500">{row.desc}</p>
                </div>
                {toggle(row.value, row.set)}
              </div>
            ))}
          </div>
        </section>

        {/* Step 4 - Providers & caps */}
        <section className="glass-panel p-6">
          <h2 className="font-medium">4 · Provider defaults &amp; caps</h2>
          <p className="text-xs text-surface-500 mt-1">Provider keys themselves are never entered here - they live in env vars or the Providers page.</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mt-4">
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Default provider</label>
              <input type="text" value={defaultProvider} onChange={(e) => setDefaultProvider(e.target.value)} placeholder="agentrouter" className="input-field" />
            </div>
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Default model</label>
              <input type="text" value={defaultModel} onChange={(e) => setDefaultModel(e.target.value)} placeholder="deepseek-v4-flash" className="input-field" />
            </div>
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Demo budget / month (USD)</label>
              <input type="number" min={0} value={budgetMonthly} onChange={(e) => setBudgetMonthly(e.target.value)} className="input-field" />
            </div>
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Demo budget / day (USD)</label>
              <input type="number" min={0} value={budgetDaily} onChange={(e) => setBudgetDaily(e.target.value)} className="input-field" />
            </div>
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Guest chat / minute</label>
              <input type="number" min={1} value={chatPerMinute} onChange={(e) => setChatPerMinute(e.target.value)} className="input-field" />
            </div>
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Guest chat / hour</label>
              <input type="number" min={1} value={chatPerHour} onChange={(e) => setChatPerHour(e.target.value)} className="input-field" />
            </div>
          </div>
        </section>

        <button onClick={submit} disabled={saving} className="btn-primary w-full flex items-center justify-center gap-2 py-3">
          {saving ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={16} />}
          {saving ? 'Creating instance…' : 'Create instance'}
        </button>
        <p className="text-center text-[11px] text-surface-600">
          Skipped steps land on the Admin setup checklist. The full 7-step wizard is coming in a follow-up.
        </p>
      </div>
    </div>
  )
}
