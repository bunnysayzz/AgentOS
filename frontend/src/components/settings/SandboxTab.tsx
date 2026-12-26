import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'

interface Guide { label: string; free: string; steps: string[]; url: string }
interface CredStatus {
  provider: string
  configured: boolean
  source: string | null
  hint: string | null
  fields: string[]
  env: string[]
  guide: Guide | null
}
interface ProviderHealth { name: string; available: boolean; detail: string }

const FIELD_LABELS: Record<string, string> = {
  token_id: 'Token ID',
  token_secret: 'Token secret',
  token: 'Access token',
  team_id: 'Team ID',
  project_id: 'Project ID',
  api_key: 'API key',
}

/** Host sandbox setup (superuser): paste a free-tier key once, it is
 * stored encrypted server-side and never shown again. Env wins. */
export default function SandboxTab() {
  const qc = useQueryClient()
  const [values, setValues] = useState<Record<string, Record<string, string>>>({})
  const [message, setMessage] = useState('')
  const { data, isLoading } = useQuery({
    queryKey: ['sandbox-credentials'],
    queryFn: () => api.get('/sandbox/credentials').then((r) => r.data),
  })
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['sandbox-credentials'] })
    void qc.invalidateQueries({ queryKey: ['sandbox-status'] })
  }
  const save = useMutation({
    mutationFn: (provider: string) =>
      api.put(`/sandbox/credentials/${provider}`, values[provider] || {}),
    onSuccess: (_r, provider) => {
      setValues((v) => ({ ...v, [provider]: {} }))
      setMessage(`${provider} saved. Python tools can run in that sandbox now.`)
      invalidate()
    },
    onError: (err: unknown) => {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setMessage(detail || 'Save failed.')
    },
  })
  const remove = useMutation({
    mutationFn: (provider: string) => api.delete(`/sandbox/credentials/${provider}`),
    onSuccess: () => { setMessage('Removed.'); invalidate() },
    onError: (err: unknown) => {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setMessage(detail || 'Remove failed.')
    },
  })

  if (isLoading) return <p className="text-sm text-surface-400">Loading sandbox setup…</p>
  const credentials: CredStatus[] = data?.credentials || []
  const providers: ProviderHealth[] = data?.status?.providers || []
  const selected: string | null = data?.status?.selected || null

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-base font-semibold text-surface-100">Python sandbox</h2>
        <p className="text-sm text-surface-400 mt-1">
          Python code tools run in a real sandbox, never unsandboxed on this host.
          {selected
            ? ` Auto currently picks ${selected}.`
            : ' No provider is ready yet, so Python tools save but refuse to run. Paste a free-tier key below.'}
        </p>
        <ul className="mt-3 space-y-1 text-xs text-surface-500">
          {providers.map((p) => (
            <li key={p.name}>
              <span className={p.available ? 'text-emerald-400' : 'text-surface-500'}>
                {p.available ? '●' : '○'} {p.name}
              </span>{' '}
              {p.detail}
            </li>
          ))}
        </ul>
      </div>
      {message && <p className="text-sm text-surface-300" role="status">{message}</p>}
      {credentials.map((cred) => (
        <section key={cred.provider} className="border border-surface-700 rounded-lg p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-surface-100">
              {cred.guide?.label || cred.provider}
            </h3>
            <span className="text-xs text-surface-400">
              {cred.configured
                ? `Configured via ${cred.source}${cred.hint ? ` (${cred.hint})` : ''}`
                : 'Not configured'}
            </span>
          </div>
          {cred.guide && (
            <>
              <p className="text-xs text-surface-400">{cred.guide.free}</p>
              <ol className="list-decimal ml-5 text-xs text-surface-400 space-y-1">
                {cred.guide.steps.map((step) => <li key={step}>{step}</li>)}
              </ol>
              <a href={cred.guide.url} target="_blank" rel="noreferrer" className="text-xs underline text-surface-300">
                Open {cred.guide.label} key page
              </a>
            </>
          )}
          {cred.source !== 'env' && (
            <div className="space-y-2">
              {cred.fields.map((field) => (
                <label key={field} className="block text-xs text-surface-400">
                  {FIELD_LABELS[field] || field}
                  <input
                    type="password"
                    autoComplete="off"
                    aria-label={`${cred.provider} ${FIELD_LABELS[field] || field}`}
                    className="input-field mt-1 w-full"
                    value={values[cred.provider]?.[field] || ''}
                    onChange={(e) =>
                      setValues((v) => ({
                        ...v,
                        [cred.provider]: { ...(v[cred.provider] || {}), [field]: e.target.value },
                      }))}
                  />
                </label>
              ))}
              <div className="flex gap-2">
                <button type="button" className="btn-primary" disabled={save.isPending}
                  onClick={() => save.mutate(cred.provider)}>
                  Save {cred.guide?.label || cred.provider} key
                </button>
                {cred.configured && (
                  <button type="button" className="btn-secondary" disabled={remove.isPending}
                    onClick={() => remove.mutate(cred.provider)}>
                    Remove
                  </button>
                )}
              </div>
              <p className="text-xs text-surface-500">
                Stored encrypted on the server, never shown again, never sent into the sandbox.
                Or set {cred.env.join(' + ')} in env instead, env wins.
              </p>
            </div>
          )}
        </section>
      ))}
      <p className="text-xs text-surface-500">
        Self-hosted instead: Microsandbox on a KVM host, or Docker with the gVisor
        runtime. The browser Pyodide tier in the tool editor runs pure Python in
        your own tab for test runs only.
      </p>
    </div>
  )
}
