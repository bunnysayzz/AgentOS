import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { KeyIcon, PlusIcon, Trash2Icon } from '@/components/Icons'
import api from '@/services/api'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import { SkeletonCard } from '@/components/Skeleton'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { confirm } from '@/stores/confirmStore'
import { keys } from '@/api/keys'

interface Secret { id: string; name: string; slug: string; description?: string; environment?: string; provider?: string; created_at: string }

// The slug is made from the name, never typed: same underscore style
// the backend falls back to when no slug is sent.
function slugifySecret(name: string): string {
  const slug = name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
  return slug || 'secret'
}

export default function Secrets() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Secrets" description="Select a workspace to view secrets" wsId={wsId}>
      {(wsId) => <SecretsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function SecretsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const [form, setForm] = useState({ name: '', slug: '', description: '', value: '', environment: '', provider: 'generic' })
  // Show-once: the value is never returned by the API, so the only copy
  // the user ever sees is the one they just typed. Show it once after
  // creation with a copy button, then drop it from state on dismiss.
  const [justCreated, setJustCreated] = useState<{ name: string; slug: string; value: string } | null>(null)
  const [copied, setCopied] = useState(false)
  // GitHub connection test: one cheap search, shows the quota GitHub
  // reports. The token itself is never returned by the endpoint.
  const [ghTest, setGhTest] = useState<{ ok: boolean; data?: { authenticated: boolean; search_per_minute: number; remaining: number | null; reset_at: string | null; code_search_per_minute: number }; error?: string } | null>(null)
  const [ghTesting, setGhTesting] = useState(false)
  const testGithub = async () => {
    setGhTesting(true)
    try {
      const r = await api.post(`/workspaces/${wsId}/tools/github-search/test-connection`)
      setGhTest(r.data)
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setGhTest({ ok: false, error: detail || 'Connection test failed.' })
    } finally {
      setGhTesting(false)
    }
  }

  const { data: secrets, isLoading } = useQuery({
    queryKey: keys.secrets(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/secrets/`).then((r) => r.data),
    enabled: !!wsId,
  })

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: (d: typeof form) => api.post(`/workspaces/${wsId}/secrets/`, d).then((r) => r.data),
    onSuccess: (data, vars) => {
      // The new row lands in the list cache at once, not when the
      // refetch happens to land: same pattern as the workspace create
      // (#218). The invalidate below still refetches so the server
      // stays the source of truth.
      if (data?.id) {
        const row: Secret = {
          id: String(data.id),
          name: String(data.name ?? vars.name),
          slug: String(data.slug ?? vars.slug ?? slugifySecret(vars.name)),
          description: (data.description as string | undefined) ?? vars.description,
          environment: (data.environment as string | undefined) ?? vars.environment,
          provider: (data.provider as string | undefined) ?? vars.provider,
          created_at: typeof data.created_at === 'string' ? data.created_at : new Date().toISOString(),
        }
        qc.setQueryData<Secret[]>(keys.secrets(wsId), (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((s) => s.id === row.id) ? list : [...list, row]
        })
      }
      qc.invalidateQueries({ queryKey: keys.secrets(wsId) }); qc.invalidateQueries({ queryKey: keys.dashboardStats() });
      setShowCreate(false);
      setJustCreated({ name: vars.name, slug: vars.slug || vars.name.toLowerCase().replace(/[^a-z0-9_]/g, '_'), value: vars.value });
      setCopied(false);
      setForm({ name: '', slug: '', description: '', value: '', environment: '', provider: 'generic' });
    },
  })

  const { mutate: remove } = useMutation({
    mutationFn: (id: string) => api.delete(`/workspaces/${wsId}/secrets/${id}`),
    // Optimistic delete: the row leaves the list at once, comes back
    // if the delete fails. The invalidate still refetches so the
    // server wins.
    onMutate: async (id) => {
      await qc.cancelQueries({ queryKey: keys.secrets(wsId) })
      const previous = qc.getQueryData<Secret[]>(keys.secrets(wsId))
      qc.setQueryData<Secret[]>(keys.secrets(wsId), (old) =>
        Array.isArray(old) ? old.filter((s) => s.id !== id) : old,
      )
      return { previous }
    },
    onError: (_e, _vars, context) => {
      if (context?.previous) qc.setQueryData(keys.secrets(wsId), context.previous)
    },
    onSettled: () => { qc.invalidateQueries({ queryKey: keys.secrets(wsId) }); qc.invalidateQueries({ queryKey: keys.dashboardStats() }) },
  })

  const list: Secret[] = Array.isArray(secrets) ? secrets : []


  return (
    <div className="space-y-6">
      <PageHeader
        title="Secrets"
        subtitle={`${list.length} secret${list.length !== 1 ? 's' : ''}`}
        workspacePicker
        actions={<button onClick={() => setShowCreate(true)} className="btn-primary flex items-center gap-2"><PlusIcon size={16} />New Secret</button>}
      />

      <p className="text-xs text-surface-500 -mt-3">
        All keys and secrets in one place: <Link to="/keys" className="text-primary-400 hover:text-primary-300">Keys &amp; Secrets</Link> explains which kind goes where.
      </p>

      {/* How secrets are used: by reference, resolved server-side only */}
      <div className="rounded-2xl bg-surface-800/50 border border-surface-700/50 p-4">
        <p className="text-sm font-medium">Use secrets in agents, tools and MCP servers</p>
        <p className="text-xs text-surface-500 mt-1 leading-relaxed">
          Write <code className="font-mono text-surface-300">{`{{secrets.${list[0]?.slug || 'MY_KEY'}}}`}</code> in an
          agent&apos;s instructions, a tool&apos;s auth config, or an MCP server header. The value is filled in on the
          server at run time only: it is never shown in the UI, never stored in the agent, and never travels in an
          exported or cloned agent. A missing secret fails the run with a clear error instead of sending a blank value.
        </p>
      </div>

      {/* GitHub key: the secret the GitHub Search tool reads */}
      <div className="rounded-2xl bg-surface-800/50 border border-surface-700/50 p-4">
        <p className="text-sm font-medium">GitHub key</p>
        <p className="text-xs text-surface-500 mt-1 leading-relaxed">
          The GitHub Search tool reads its token from here. Add one as a secret with
          the exact slug: <code className="font-mono text-surface-300">GITHUB_TOKEN</code> (a fine-grained
          token with no permissions is enough for code search,{' '}
          <a href="https://github.com/settings/tokens?type=beta" target="_blank" rel="noreferrer" className="text-surface-300 underline">github.com/settings/tokens</a>).
          Public repos and issues work without one, at 10 searches a minute instead of 30.
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button onClick={testGithub} disabled={ghTesting} className="btn-secondary text-sm flex items-center gap-2">
            {ghTesting ? <div className="w-4 h-4 border-2 border-surface-400/30 border-t-surface-400 rounded-full animate-spin" /> : null}
            {ghTesting ? 'Testing…' : 'Test connection'}
          </button>
          {ghTest && ghTest.ok && ghTest.data && (
            <p className="text-xs text-surface-400">
              Connected{ghTest.data.authenticated ? ' with token' : ' (no token, public search only)'}: {ghTest.data.search_per_minute} searches/min
              {ghTest.data.remaining !== null ? `, ${ghTest.data.remaining} left` : ''}
              {ghTest.data.reset_at ? `, resets ${new Date(ghTest.data.reset_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : ''}.
              Code search is {ghTest.data.code_search_per_minute}/min.
            </p>
          )}
          {ghTest && !ghTest.ok && (
            <p className="text-xs text-red-400">{ghTest.error || 'Connection test failed.'}</p>
          )}
        </div>
      </div>

      {/* Web search keys: the two secrets the Web Search tool reads */}
      <div className="rounded-2xl bg-surface-800/50 border border-surface-700/50 p-4">
        <p className="text-sm font-medium">Web search keys</p>
        <p className="text-xs text-surface-500 mt-1 leading-relaxed">
          The Web Search and Web Extract tools read their keys from here, nothing else. Add one as a secret with
          the exact slug: <code className="font-mono text-surface-300">TAVILY_API_KEY</code> (free 1,000 credits a month,{' '}
          <a href="https://tavily.com" target="_blank" rel="noreferrer" className="text-surface-300 underline">tavily.com</a>) or{' '}
          <code className="font-mono text-surface-300">EXA_API_KEY</code> (free $10 a month,{' '}
          <a href="https://exa.ai" target="_blank" rel="noreferrer" className="text-surface-300 underline">exa.ai</a>).
          With no key, search falls back to a no-key provider with thin results.
        </p>
      </div>

      {/* Show-once: the value is never returned by the API again */}
      {justCreated && (
        <div className="rounded-2xl bg-amber-500/10 border border-amber-500/30 p-4 space-y-2">
          <p className="text-sm font-medium text-amber-300">Secret saved: {justCreated.name}</p>
          <p className="text-xs text-surface-400 leading-relaxed">
            Copy this value now. It is shown once only and can never be retrieved again.
            Reference it as <code className="font-mono text-surface-200">{`{{secrets.${justCreated.slug}}}`}</code>.
          </p>
          <div className="flex flex-col sm:flex-row gap-2">
            <code className="flex-1 min-w-0 break-all rounded-lg bg-surface-950/70 border border-surface-700/30 px-3 py-2 font-mono text-xs text-surface-200">{justCreated.value}</code>
            <button
              onClick={async () => { try { await navigator.clipboard.writeText(justCreated.value); setCopied(true) } catch { /* clipboard unavailable */ } }}
              className="btn-secondary text-sm flex-shrink-0"
            >
              {copied ? 'Copied' : 'Copy'}
            </button>
            <button onClick={() => setJustCreated(null)} className="btn-secondary text-sm flex-shrink-0">Done</button>
          </div>
        </div>
      )}

      {isLoading ? (
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : list.length === 0 ? (
        <EmptyState
          icon={<KeyIcon size={24} />}
          title="No secrets yet"
          description="Store encrypted API keys and credentials"
          action={<button onClick={() => setShowCreate(true)} className="btn-primary">Add Secret</button>}
        />
      ) : (
        <div className="grid gap-3">{list.map((sec) => (
          <div key={sec.id} className="card flex items-center justify-between gap-3 group">
            <div className="flex items-center gap-4 min-w-0 flex-1">
              <div className="w-10 h-10 rounded-xl bg-amber-500/10 border border-amber-500/10 flex items-center justify-center flex-shrink-0"><KeyIcon size={18} className="text-amber-400" /></div>
              <div className="min-w-0"><p className="font-medium truncate">{sec.name}</p><p className="text-xs text-surface-500 truncate">/{sec.slug}{sec.environment ? ` · ${sec.environment}` : ''} · use as {`{{secrets.${sec.slug}}}`}</p></div>
            </div>
            <button onClick={() => confirm.danger('Delete Secret?', `Delete "${sec.name}"? This cannot be undone.`, async () => remove(sec.id))} className="w-8 h-8 rounded-lg flex items-center justify-center hover:bg-red-500/10 text-surface-500 hover:text-red-400 transition-all flex-shrink-0">
              <Trash2Icon size={14} />
            </button>
          </div>
        ))}</div>
      )}
      {showCreate && (
        <CreateModal
          title="Add Secret"
          onClose={() => setShowCreate(false)}
          footer={
            <>
              <button onClick={() => setShowCreate(false)} className="btn-secondary flex-1">Cancel</button>
              <button onClick={() => create({ ...form, slug: slugifySecret(form.name) })} disabled={!form.name.trim() || !form.value.trim() || creating} className="btn-primary flex-1 flex items-center justify-center gap-2">
                {creating ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><PlusIcon size={16} />Add</>}
              </button>
            </>
          }
        >
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="OpenAI API Key" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input-field" />{form.name.trim() && <p className="text-xs text-surface-500 mt-1">Saved as <code className="font-mono">{`{{secrets.${slugifySecret(form.name)}}}`}</code>. The slug is made from the name.</p>}</div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Value <span className="text-red-400">*encrypted at rest</span></label><input type="password" placeholder="sk-..." value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })} className="input-field" /></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Environment</label><select value={form.environment} onChange={(e) => setForm({ ...form, environment: e.target.value })} className="input-field"><option value="">Any</option><option value="development">Development</option><option value="staging">Staging</option><option value="production">Production</option></select></div>
        </CreateModal>
      )}
    </div>
  )
}
