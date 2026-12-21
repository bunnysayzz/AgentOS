import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import {
  AlertTriangleIcon, CheckIcon, CpuIcon, PlusIcon, ServerIcon,
  RefreshCwIcon, Trash2Icon,
} from '@/components/Icons'
import { cn } from '@/utils/cn'
import { confirm } from '@/stores/confirmStore'
import { keys } from '@/api/keys'
import { useIsGuest } from '@/utils/guest'

/** One-click add from the curated marketplace: the card prefills this
 * form. Env lines arrive as KEY={{secrets.KEY}} so the value stays in
 * Secrets and is resolved server-side at verify/call time. */
export interface MarketplacePrefill {
  name: string
  url: string | null
  transport: string
  auth_type: string
  command: string
  args: string[]
  env_vars: string[]
}

/** A user-added MCP server: remote URL or stdio command, with auth. */
export interface CustomMcpServer {
  id: string
  workspace_id: string | null
  name: string
  url: string | null
  transport: string
  auth_type: string
  has_auth_token: boolean
  header_names: string[]
  env_names: string[]
  command: string | null
  args: string[] | null
  timeout_seconds: number
  enabled: boolean
  tool_count: number | null
  tools: { name: string; description?: string }[] | null
  last_tested_at: string | null
  last_error: string | null
}

interface VerifyResult {
  success: boolean
  message: string
  tools: { name: string; description?: string }[]
}

const EMPTY_FORM = {
  name: '',
  url: '',
  transport: 'streamable-http',
  auth_type: 'none',
  auth_token: '',
  headers: '',
  command: '',
  args: '',
  env: '',
  timeout_seconds: '15',
}

/** Your MCP servers: add any server by URL, verify it, enable/disable it.

 * Streamable HTTP first, SSE second; stdio is admin-only, disabled by
 * default, and gated by a command allowlist on the server. Header values
 * may reference {{secrets.NAME}}: they are resolved server-side at call
 * time and never come back to the browser. Enabled servers expose their
 * tools to every agent in this workspace; a server that is down fails
 * agent runs loudly instead of answering without its tools.
 */
export default function CustomMcpServers({ wsId, hasWorkspaces, prefill, onPrefillUsed }: {
  wsId: string | null
  /** False when the user has no workspaces at all. Unknown (undefined)
   * keeps the old hint: workspaces exist but none is selected. */
  hasWorkspaces?: boolean
  prefill?: MarketplacePrefill | null
  onPrefillUsed?: () => void
}) {
  const isGuest = useIsGuest()
  const qc = useQueryClient()
  const [form, setForm] = useState(EMPTY_FORM)
  const [verify, setVerify] = useState<VerifyResult | null>(null)
  const [showForm, setShowForm] = useState(false)
  const appliedPrefill = useRef('')

  // One-click add from the marketplace: prefill the form, open it, and
  // run Verify Connection right away when the prefill is complete (a
  // token-bearing prefill resolves {{secrets.NAME}} server-side; when
  // the secret does not exist yet the verify fails with a clear message
  // and the user pastes the token instead).
  useEffect(() => {
    if (!prefill) return
    const key = `${prefill.name}|${prefill.url || ''}|${prefill.command}`
    if (appliedPrefill.current === key) return
    appliedPrefill.current = key
    const next = {
      ...EMPTY_FORM,
      name: prefill.name,
      url: prefill.url || '',
      transport: prefill.transport,
      auth_type: prefill.auth_type,
      auth_token: prefill.auth_type === 'bearer' && prefill.env_vars.length ? `{{secrets.${prefill.env_vars[0]}}}` : '',
      command: prefill.command,
      args: prefill.args.join(' '),
      env: prefill.env_vars.map((v) => `${v}={{secrets.${v}}}`).join('\n'),
    }
    setForm(next)
    setVerify(null)
    setShowForm(true)
    onPrefillUsed?.()
    const complete =
      !!next.name.trim() &&
      (next.transport === 'stdio' ? !!next.command.trim() : !!next.url.trim()) &&
      (next.auth_type !== 'bearer' || !!next.auth_token.trim())
    if (complete) verifyMutation.mutate(buildBody(next))
    // Prefill only - run once per prefill.
  }, [prefill])

  const { data: servers, isLoading } = useQuery({
    queryKey: keys.customMcpServers(wsId),
    queryFn: () => api.get<CustomMcpServer[]>(`/workspaces/${wsId}/mcp-servers`).then((r) => r.data),
    enabled: !!wsId,
  })
  const list: CustomMcpServer[] = Array.isArray(servers) ? servers : []

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: keys.customMcpServers(wsId) })
    // MCP tools feed the tools list, agent tool pickers and canvas.
    qc.invalidateQueries({ queryKey: keys.tools(wsId) })
    qc.invalidateQueries({ queryKey: keys.agents(wsId) })
    qc.invalidateQueries({ queryKey: keys.mcpTools(wsId) })
    qc.invalidateQueries({ queryKey: keys.dashboardStats(wsId) })
  }

  const verifyMutation = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api.post<VerifyResult>(`/workspaces/${wsId}/mcp-servers/verify`, body).then((r) => r.data),
    onSuccess: (data) => {
      setVerify(data)
      if (data.success) toast.success(`Connected: ${data.tools.length} tool${data.tools.length !== 1 ? 's' : ''} found`)
      else toast.error('Verification failed', data.message)
    },
    onError: (err: unknown) => {
      setVerify({ success: false, message: apiErrorMessage(err, 'Verification failed'), tools: [] })
      toast.error('Verification failed', apiErrorMessage(err))
    },
  })

  const saveMutation = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api.post(`/workspaces/${wsId}/mcp-servers`, body).then((r) => r.data),
    onSuccess: (data: CustomMcpServer) => {
      invalidate()
      setForm(EMPTY_FORM)
      setVerify(null)
      setShowForm(false)
      if (data.last_error) toast.error(`"${data.name}" saved, but the connection test failed`, data.last_error)
      else toast.success(`MCP server "${data.name}" added`, `${data.tool_count ?? 0} tools found`)
    },
    onError: (err: unknown) => toast.error('Failed to add server', apiErrorMessage(err)),
  })

  const testMutation = useMutation({
    mutationFn: (id: string) =>
      api.post<VerifyResult>(`/workspaces/${wsId}/mcp-servers/${id}/test`).then((r) => r.data),
    onSuccess: (data) => {
      invalidate()
      if (data.success) toast.success(`Connected: ${data.tools.length} tool${data.tools.length !== 1 ? 's' : ''} found`)
      else toast.error('Connection test failed', data.message)
    },
    onError: (err: unknown) => toast.error('Connection test failed', apiErrorMessage(err)),
  })

  const toggleMutation = useMutation({
    mutationFn: ({ id, enable }: { id: string; enable: boolean }) =>
      api.post(`/workspaces/${wsId}/mcp-servers/${id}/${enable ? 'enable' : 'disable'}`).then((r) => r.data),
    onSuccess: (_, vars) => {
      invalidate()
      toast.success(vars.enable ? 'Server enabled' : 'Server disabled')
    },
    onError: (err: unknown) => toast.error('Failed to update server', apiErrorMessage(err)),
  })

  const deleteMutation = useMutation({
    mutationFn: (id: string) => api.delete(`/workspaces/${wsId}/mcp-servers/${id}`),
    onSuccess: () => { invalidate(); toast.success('MCP server removed') },
    onError: (err: unknown) => toast.error('Failed to remove server', apiErrorMessage(err)),
  })

  const isStdio = form.transport === 'stdio'
  const isRemote = !isStdio
  const canVerify =
    !!form.name.trim() &&
    (isStdio ? !!form.command.trim() : !!form.url.trim()) &&
    (form.auth_type !== 'bearer' || !!form.auth_token.trim())

  const buildBody = (values = form): Record<string, unknown> => {
    const headers: Record<string, string> = {}
    for (const line of values.headers.split('\n')) {
      const idx = line.indexOf(':')
      if (idx > 0) headers[line.slice(0, idx).trim()] = line.slice(idx + 1).trim()
    }
    const env: Record<string, string> = {}
    for (const line of values.env.split('\n')) {
      const idx = line.indexOf('=')
      if (idx > 0) env[line.slice(0, idx).trim()] = line.slice(idx + 1).trim()
    }
    const isStdioBody = values.transport === 'stdio'
    return {
      name: values.name.trim(),
      url: !isStdioBody ? values.url.trim() : null,
      transport: values.transport,
      auth_type: values.auth_type,
      auth_token: values.auth_token.trim() || null,
      headers: Object.keys(headers).length ? headers : null,
      command: isStdioBody ? values.command.trim() : null,
      args: isStdioBody && values.args.trim() ? values.args.trim().split(/\s+/) : null,
      env: isStdioBody && Object.keys(env).length ? env : null,
      timeout_seconds: Math.max(5, Math.min(120, parseInt(values.timeout_seconds, 10) || 15)),
    }
  }

  if (!wsId) {
    return (
      <div className="rounded-2xl bg-surface-800/50 border border-surface-700/50 p-4">
        <p className="text-sm font-medium">Your MCP servers</p>
        <p className="text-xs text-surface-500 mt-1">
          {hasWorkspaces === false ? (
            // No workspaces exist, so there is no sidebar switcher to
            // pick from: the old hint pointed at a control that is not
            // there. Point at the page where one is created instead.
            <>
              <Link to="/workspaces" className="text-primary-400 hover:text-primary-300">Create a workspace first</Link>
              {' '}to add MCP servers to it.
            </>
          ) : (
            'Pick a workspace first (workspace switcher in the sidebar) to add MCP servers to it.'
          )}
        </p>
      </div>
    )
  }

  return (
    <div className="space-y-3" id="mcp-servers-form">
      <div className="flex flex-col sm:flex-row sm:items-center gap-2 sm:justify-between">
        <div className="min-w-0">
          <h2 className="microlabel">Your MCP servers</h2>
          <p className="text-xs text-surface-500 mt-1">
            Add any MCP server by URL. Enabled servers expose their tools to every agent in this workspace.
          </p>
        </div>
        {isGuest ? (
          <Link to="/login?next=/mcp&reason=Adding+MCP+servers+needs+an+account" className="btn-primary flex items-center justify-center gap-2 text-sm w-full sm:w-auto flex-shrink-0">
            <PlusIcon size={15} />
            Sign in to add
          </Link>
        ) : (
          <button
            onClick={() => setShowForm(!showForm)}
            className="btn-primary flex items-center justify-center gap-2 text-sm w-full sm:w-auto flex-shrink-0"
          >
            <PlusIcon size={15} />
            {showForm ? 'Close form' : 'Add MCP server'}
          </button>
        )}
      </div>

      {showForm && !isGuest && (
        <div className="glass-panel p-5 space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="min-w-0">
              <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-name">Name *</label>
              <input id="mcp-name" type="text" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="e.g. My search server" className="input-field w-full" autoComplete="off" />
            </div>
            <div className="min-w-0">
              <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-transport">Transport</label>
              <select id="mcp-transport" value={form.transport} onChange={(e) => { setForm({ ...form, transport: e.target.value }); setVerify(null) }} className="input-field w-full">
                <option value="streamable-http">Streamable HTTP</option>
                <option value="sse">SSE</option>
                <option value="stdio">stdio (admin-only, allowlisted)</option>
              </select>
            </div>
          </div>

          {isRemote ? (
            <div className="min-w-0">
              <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-url">Server URL *</label>
              <input id="mcp-url" type="url" value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} placeholder="https://my-mcp.example.com/mcp" className="input-field w-full font-mono text-sm" autoComplete="off" spellCheck={false} />
              <p className="text-[11px] text-surface-500 mt-1">Private and loopback URLs are blocked in hosted mode. Local mode allows them.</p>
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="min-w-0">
                <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-command">Command *</label>
                <input id="mcp-command" type="text" value={form.command} onChange={(e) => setForm({ ...form, command: e.target.value })} placeholder="npx" className="input-field w-full font-mono text-sm" autoComplete="off" />
              </div>
              <div className="min-w-0">
                <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-args">Arguments</label>
                <input id="mcp-args" type="text" value={form.args} onChange={(e) => setForm({ ...form, args: e.target.value })} placeholder="-y @modelcontextprotocol/server-fetch" className="input-field w-full font-mono text-sm" autoComplete="off" />
              </div>
            </div>
          )}

          {isStdio && (
            <div className="min-w-0">
              <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-env">Environment variables (one per line, KEY=value)</label>
              <textarea id="mcp-env" value={form.env} onChange={(e) => setForm({ ...form, env: e.target.value })} placeholder={'FIRECRAWL_API_KEY={{secrets.FIRECRAWL_API_KEY}}'} rows={2} className="input-field w-full font-mono text-sm" spellCheck={false} />
              <p className="text-[11px] text-surface-500 mt-1">A {'{{secrets.NAME}}'} reference is resolved server-side at call time and never shown again.</p>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="min-w-0">
              <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-auth">Auth</label>
              <select id="mcp-auth" value={form.auth_type} onChange={(e) => setForm({ ...form, auth_type: e.target.value })} className="input-field w-full">
                <option value="none">None</option>
                <option value="bearer">Bearer token</option>
                <option value="headers">Custom headers</option>
              </select>
            </div>
            <div className="min-w-0">
              <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-timeout">Timeout (seconds, 5-120)</label>
              <input id="mcp-timeout" type="number" min={5} max={120} value={form.timeout_seconds} onChange={(e) => setForm({ ...form, timeout_seconds: e.target.value })} className="input-field w-full" />
            </div>
          </div>

          {form.auth_type === 'bearer' && (
            <div className="min-w-0">
              <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-token">Bearer token *</label>
              <input id="mcp-token" type="password" value={form.auth_token} onChange={(e) => setForm({ ...form, auth_token: e.target.value })} placeholder="Token, or {{secrets.MY_MCP_KEY}}" className="input-field w-full font-mono text-sm" autoComplete="off" spellCheck={false} />
              <p className="text-[11px] text-surface-500 mt-1">A {'{{secrets.NAME}}'} reference is resolved server-side at call time and never shown again.</p>
            </div>
          )}
          {form.auth_type === 'headers' && (
            <div className="min-w-0">
              <label className="block text-xs text-surface-500 mb-1" htmlFor="mcp-headers">Custom headers (one per line, Name: value)</label>
              <textarea id="mcp-headers" value={form.headers} onChange={(e) => setForm({ ...form, headers: e.target.value })} placeholder={'X-Api-Key: {{secrets.MY_KEY}}\nX-Tenant: acme'} rows={3} className="input-field w-full font-mono text-sm" spellCheck={false} />
            </div>
          )}

          <div className="flex flex-col sm:flex-row gap-2">
            <button
              onClick={() => verifyMutation.mutate(buildBody())}
              disabled={!canVerify || verifyMutation.isPending}
              className="btn-secondary flex items-center justify-center gap-2 text-sm w-full sm:w-auto"
            >
              {verifyMutation.isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <RefreshCwIcon size={14} />}
              {verifyMutation.isPending ? 'Verifying…' : 'Verify connection'}
            </button>
            <button
              onClick={() => saveMutation.mutate(buildBody())}
              disabled={!canVerify || saveMutation.isPending}
              className="btn-primary flex items-center justify-center gap-2 text-sm w-full sm:w-auto"
            >
              {saveMutation.isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <PlusIcon size={15} />}
              {saveMutation.isPending ? 'Saving…' : 'Save server'}
            </button>
          </div>

          {verify && (
            <div className={cn('flex items-start gap-2 px-4 py-3 rounded-xl text-sm border', verify.success ? 'bg-emerald-500/10 border-emerald-500/20 text-emerald-400' : 'bg-red-500/10 border-red-500/20 text-red-400')}>
              {verify.success ? <CheckIcon size={16} className="flex-shrink-0 mt-0.5" /> : <AlertTriangleIcon size={16} className="flex-shrink-0 mt-0.5" />}
              <span className="min-w-0 break-words">
                {verify.message}
                {verify.success && verify.tools.length > 0 && (
                  <>: {verify.tools.map((t) => t.name).join(', ')}</>
                )}
              </span>
            </div>
          )}
        </div>
      )}

      {isLoading ? (
        <p className="text-sm text-surface-500">Loading your servers…</p>
      ) : list.length === 0 ? (
        <p className="text-sm text-surface-500">{isGuest ? 'No MCP servers in this demo yet. Sign in to add your own, or copy a config from the marketplace below.' : 'No custom MCP servers yet. Add one above, or copy a config from the marketplace below.'}</p>
      ) : (
        <div className="grid gap-3">
          {list.map((server) => (
            <div key={server.id} className="glass-panel p-4">
              <div className="flex flex-col sm:flex-row sm:items-start gap-3">
                <div className="flex items-center gap-3 min-w-0 flex-1">
                  <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-primary-500/20 to-primary-500/15 border border-primary-500/15 flex items-center justify-center flex-shrink-0">
                    {server.transport === 'stdio' ? <CpuIcon size={18} className="text-primary-400" /> : <ServerIcon size={18} className="text-primary-400" />}
                  </div>
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <p className="font-medium text-sm truncate">{server.name}</p>
                      <span className={cn('text-[10px] font-medium rounded-full px-2 py-0.5 border', server.enabled ? 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20' : 'text-surface-400 bg-surface-800/60 border-surface-700/30')}>
                        {server.enabled ? 'Enabled' : 'Disabled'}
                      </span>
                      <span className="text-[10px] font-medium rounded-full px-2 py-0.5 border text-surface-400 bg-surface-800/60 border-surface-700/30">{server.transport}</span>
                      {server.workspace_id !== wsId && (
                        <span className="text-[10px] font-medium rounded-full px-2 py-0.5 border text-surface-400 bg-surface-800/60 border-surface-700/30">Instance</span>
                      )}
                    </div>
                    <p className="text-xs text-surface-500 mt-0.5 truncate">
                      {server.url ? server.url : `${server.command || ''} ${(server.args || []).join(' ')}`}
                      {server.tool_count != null ? ` · ${server.tool_count} tool${server.tool_count !== 1 ? 's' : ''}` : ''}
                    </p>
                  </div>
                </div>
                {isGuest ? (
                  <p className="text-xs text-surface-500 flex-shrink-0">Read-only demo</p>
                ) : server.workspace_id === wsId ? (
                  <div className="flex flex-wrap gap-2 flex-shrink-0">
                    <button onClick={() => testMutation.mutate(server.id)} disabled={testMutation.isPending} className="btn-secondary text-xs">Test</button>
                    <button onClick={() => toggleMutation.mutate({ id: server.id, enable: !server.enabled })} disabled={toggleMutation.isPending} className="btn-secondary text-xs">
                      {server.enabled ? 'Disable' : 'Enable'}
                    </button>
                    <button
                      onClick={() => confirm.danger('Remove MCP server?', `Remove "${server.name}"? Agents using this server will fail loudly until it is fixed or removed.`, async () => deleteMutation.mutate(server.id))}
                      className="btn-secondary text-xs text-red-400 hover:text-red-300 flex items-center gap-1"
                    >
                      <Trash2Icon size={12} />
                    </button>
                  </div>
                ) : (
                  <p className="text-xs text-surface-500 flex-shrink-0">
                    Managed by the instance admin
                  </p>
                )}
              </div>

              {server.last_error && (
                <div className="mt-3 flex items-start gap-2 px-3 py-2 rounded-lg bg-red-500/10 border border-red-500/20 text-xs text-red-400">
                  <AlertTriangleIcon size={14} className="flex-shrink-0 mt-0.5" />
                  <span className="min-w-0 break-words">Last connection failed: {server.last_error}. Agents using this server will fail loudly until it is fixed or disabled.</span>
                </div>
              )}

              {server.tools && server.tools.length > 0 && (
                <div className="flex flex-wrap gap-1.5 mt-3">
                  {server.tools.map((t) => (
                    <span key={t.name} title={t.description || t.name} className="px-2 py-0.5 rounded-md text-[11px] bg-surface-800/60 text-surface-300 border border-surface-700/30 font-mono truncate max-w-full">
                      {t.name}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
