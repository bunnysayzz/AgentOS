import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'

interface ProviderHealth { name: string; available: boolean; detail: string }

/** Host sandbox status (superuser). No provider needs an external
 * key: monty runs Python tools on this server by default, and
 * microsandbox / docker_gvisor are self-hosted full CPython. */
export default function SandboxTab() {
  const { data, isLoading } = useQuery({
    queryKey: keys.sandboxHostStatus,
    queryFn: () => api.get('/sandbox/status').then((r) => r.data),
  })

  if (isLoading) return <p className="text-sm text-surface-400">Loading sandbox status…</p>
  const providers: ProviderHealth[] = data?.status?.providers || []
  const selected: string | null = data?.status?.selected || null

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-base font-semibold text-surface-100">Python sandbox</h2>
        <p className="text-sm text-surface-400 mt-1">
          Python code tools run in a sandbox on this server, never unsandboxed
          on the host, and no external key or account is needed.
          {selected
            ? ` Auto currently picks ${selected}.`
            : ' No provider is ready on this host yet.'}
        </p>
        <p className="text-sm text-surface-400 mt-2">
          Monty is the default: a sandboxed Python subset with no filesystem,
          environment or network access, except exact https hosts a tool
          allowlists. It has no third-party packages, so no numpy, pandas or
          requests, and some stdlib modules are absent. For full CPython with
          packages, self-host Microsandbox on a KVM host or Docker with the
          gVisor runtime and pick that provider on the tool.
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
      <p className="text-xs text-surface-500">
        The browser Pyodide tier in the tool editor runs pure Python in your
        own tab for test runs only. Set AGENTOS_SANDBOX_PROVIDER to monty,
        microsandbox, docker_gvisor, pyodide or none to pin the host default.
      </p>
    </div>
  )
}
