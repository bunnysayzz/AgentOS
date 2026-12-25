import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangleIcon, DownloadIcon, KeyIcon, GlobeIcon,
  HistoryIcon, PlayIcon, ReceiptIcon, RotateCcwIcon, ScaleIcon,
  ShieldCheckIcon, StopIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { toast } from '@/stores/toastStore'
import { apiErrorDetail } from '@/types/api'
import { formatCostUsd } from '../utils/cost'

/* Batch 10 governance panel (#409 to #414). One component, two homes:
   the Budget page gets the workspace view (simulator, cost truth,
   incident mode, changed MCP tools), the agent page gets the agent
   view (identity, A2A card, kill switch). Every button calls the
   real governance API; nothing here is decorative. */

export function formatCost(value: number | null | undefined): string {
  return formatCostUsd(value)
}

interface Quarantine {
  id: string
  kind: string
  target_id: string
  target_name?: string | null
  reason?: string | null
  killed_by?: string | null
  killed_at?: string | null
}

interface ChangedTool {
  server_id: string
  server_name?: string
  tool: string
  diff: { old_description?: string; new_description?: string | null }
}

interface Overview {
  quarantines: Quarantine[]
  changed_mcp_tools: ChangedTool[]
  policy_versions: Array<{ id: string; version: number; status: string; note?: string | null }>
  cost_truth: {
    status: string
    last_reconcile_at?: string | null
    latest?: {
      provider: string
      our_total_usd: number
      provider_total_usd?: number | null
      variance_pct?: number | null
      status: string
      note?: string
    } | null
    anomalies: Array<{ run_id: string; cost_usd: number; agent_p90_usd: number; factor: number }>
  }
}

interface SimResult {
  runs_replayed: number
  would_block: number
  would_approve: number
  would_park: number
  money_saved_usd: number
  flips: Array<{ run_id: string; from: string; to: string; reason: string; cost_usd: number; trace_path: string }>
}

export default function GovernancePanel({
  wsId,
  agentId,
}: {
  wsId: string
  agentId?: string
}) {
  const qc = useQueryClient()
  const [cap, setCap] = useState('')
  const [mode, setMode] = useState('destructive')
  const [deny, setDeny] = useState('')
  const [sim, setSim] = useState<SimResult | null>(null)
  const [provider, setProvider] = useState('openai')
  const [providerTotal, setProviderTotal] = useState('')
  const [killKind, setKillKind] = useState('agent')
  const [killTarget, setKillTarget] = useState(agentId ?? '')
  const [card, setCard] = useState<unknown>(null)
  const [cardUrl, setCardUrl] = useState('')
  const [imported, setImported] = useState<string | null>(null)

  const overview = useQuery({
    queryKey: keys.governance(wsId),
    queryFn: () => api.get<Overview>(`/workspaces/${wsId}/governance`).then((r) => r.data),
    enabled: !!wsId,
  })
  const identity = useQuery({
    queryKey: keys.agentIdentity(wsId, agentId),
    queryFn: () =>
      api.get(`/workspaces/${wsId}/governance/agents/${agentId}/identity`).then((r) => r.data),
    enabled: !!wsId && !!agentId,
  })

  const refresh = () => {
    qc.invalidateQueries({ queryKey: keys.governance(wsId) })
    qc.invalidateQueries({ queryKey: keys.agentIdentity(wsId, agentId) })
  }
  const fail = (e: unknown) => toast.error(apiErrorDetail(e) || 'Request failed')

  const simulate = useMutation({
    mutationFn: () =>
      api.post(`/workspaces/${wsId}/governance/policy/simulate`, {
        candidate: {
          budget_cap_usd: cap ? Number(cap) : null,
          approval_mode: mode,
          tool_denylist: deny.split(',').map((s) => s.trim()).filter(Boolean),
          tool_allowlist: [],
        },
        agent_id: agentId ?? null,
        limit: 50,
      }).then((r) => r.data as SimResult),
    onSuccess: (data) => setSim(data),
    onError: fail,
  })
  const promote = useMutation({
    mutationFn: () =>
      api.post(`/workspaces/${wsId}/governance/policy/promote`, {
        policy: {
          budget_cap_usd: cap ? Number(cap) : null,
          approval_mode: mode,
          tool_denylist: deny.split(',').map((s) => s.trim()).filter(Boolean),
          tool_allowlist: [],
        },
        agent_id: agentId ?? null,
        note: 'promoted from policy simulator',
      }),
    onSuccess: () => { toast.success('Policy promoted'); refresh() },
    onError: fail,
  })
  const rollback = useMutation({
    mutationFn: () => api.post(`/workspaces/${wsId}/governance/policy/rollback`),
    onSuccess: () => { toast.success('Policy rolled back'); refresh() },
    onError: fail,
  })
  const reconcile = useMutation({
    mutationFn: () =>
      api.post(`/workspaces/${wsId}/governance/cost/reconcile`, {
        provider,
        provider_total_usd: providerTotal ? Number(providerTotal) : null,
      }),
    onSuccess: () => { toast.success('Reconcile recorded'); refresh() },
    onError: fail,
  })
  const kill = useMutation({
    mutationFn: () =>
      api.post(`/workspaces/${wsId}/governance/incident/kill`, {
        kind: killKind,
        target_id: killTarget,
        reason: 'killed from governance panel',
      }),
    onSuccess: () => { toast.success('Target killed'); refresh() },
    onError: fail,
  })
  const restore = useMutation({
    mutationFn: (id: string) =>
      api.post(`/workspaces/${wsId}/governance/incident/restore/${id}`),
    onSuccess: () => { toast.success('Target restored'); refresh() },
    onError: fail,
  })
  const evidence = useMutation({
    mutationFn: () =>
      api.get(`/workspaces/${wsId}/governance/incident/evidence-pack`).then((r) => r.data),
    onSuccess: (data) => {
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = 'agentos-evidence-pack.json'
      link.click()
      URL.revokeObjectURL(url)
    },
    onError: fail,
  })
  const reapprove = useMutation({
    mutationFn: (tool: ChangedTool) =>
      api.post(
        `/workspaces/${wsId}/governance/mcp-servers/${tool.server_id}/tools/${encodeURIComponent(tool.tool)}/reapprove`,
      ),
    onSuccess: () => { toast.success('Tool re-approved'); refresh() },
    onError: fail,
  })
  const revokeIdentity = useMutation({
    mutationFn: () =>
      api.post(`/workspaces/${wsId}/governance/agents/${agentId}/identity/revoke`),
    onSuccess: () => { toast.success('Identity revoked'); refresh() },
    onError: fail,
  })
  const restoreIdentity = useMutation({
    mutationFn: () =>
      api.post(`/workspaces/${wsId}/governance/agents/${agentId}/identity/restore`),
    onSuccess: () => { toast.success('Identity restored'); refresh() },
    onError: fail,
  })
  const loadCard = useMutation({
    mutationFn: () =>
      api.get(`/workspaces/${wsId}/governance/agents/${agentId}/card`).then((r) => r.data),
    onSuccess: (data) => setCard(data),
    onError: fail,
  })

  const importCard = useMutation({
    mutationFn: () =>
      api
        .post(`/workspaces/${wsId}/governance/a2a/import`, { url: cardUrl.trim() })
        .then((r) => r.data as {
          created: boolean
          duplicate: boolean
          card_url: string
          agent: { id: string; name: string; status: string }
        }),
    onSuccess: (data) => {
      setImported(
        data.duplicate
          ? `${data.agent.name} was already imported from this card, nothing new was created.`
          : `Imported ${data.agent.name} as a draft agent. Review it on the Agents page, pick a provider and model, then activate it.`,
      )
      toast.success(data.duplicate ? 'Already imported' : 'Agent imported as draft')
      refresh()
    },
    onError: fail,
  })

  const data = overview.data && Array.isArray(overview.data.quarantines) ? overview.data : undefined
  const latestIdentity = identity.data?.latest as
    | { scopes?: string[]; expires_at?: string; last_used_at?: string | null; status?: string }
    | null
    | undefined

  return (
    <div className="space-y-4">
      {data && data.changed_mcp_tools.length > 0 && (
        <section className="glass-panel p-5" aria-label="Changed MCP tools">
          <h3 className="font-medium mb-2 flex items-center gap-2">
            <AlertTriangleIcon size={16} className="text-amber-400" />
            MCP tools changed since approval
          </h3>
          <p className="text-sm text-surface-500 mb-3">
            These tools are blocked until an admin re-approves the new description or schema.
          </p>
          <div className="space-y-2">
            {data.changed_mcp_tools.map((tool) => (
              <div
                key={`${tool.server_id}:${tool.tool}`}
                className="flex flex-wrap items-center gap-3 py-2 px-3 rounded-xl bg-amber-500/5 border border-amber-500/10"
              >
                <span className="text-sm font-medium">{tool.server_name}: {tool.tool}</span>
                <span className="text-xs text-surface-500 flex-1 min-w-[160px]">
                  was: {tool.diff.old_description || '(none)'} · now: {tool.diff.new_description || '(none)'}
                </span>
                <button
                  type="button"
                  className="btn-secondary !px-2 !py-1 text-xs flex items-center gap-1"
                  onClick={() => reapprove.mutate(tool)}
                >
                  <ShieldCheckIcon size={13} /> Re-approve
                </button>
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="glass-panel p-5" aria-label="Policy simulator">
        <h3 className="font-medium mb-2 flex items-center gap-2">
          <ScaleIcon size={16} className="text-primary-400" />
          Policy simulator
        </h3>
        <p className="text-sm text-surface-500 mb-3">
          Dry-run a candidate policy on the last 50 runs. Decisions replay only, nothing executes.
        </p>
        <div className="flex flex-wrap gap-2 items-end">
          <label className="text-xs text-surface-500">
            Budget cap USD
            <input
              aria-label="Candidate budget cap"
              type="number" min="0" step="0.01" value={cap}
              onChange={(e) => setCap(e.target.value)}
              className="input-field w-32 mt-1 block"
            />
          </label>
          <label className="text-xs text-surface-500">
            Approval mode
            <select
              aria-label="Candidate approval mode"
              value={mode} onChange={(e) => setMode(e.target.value)}
              className="input-field mt-1 block"
            >
              <option value="destructive">destructive</option>
              <option value="all">all</option>
              <option value="none">none</option>
            </select>
          </label>
          <label className="text-xs text-surface-500 flex-1 min-w-[160px]">
            Deny tools (comma separated)
            <input
              aria-label="Candidate denied tools"
              value={deny} onChange={(e) => setDeny(e.target.value)}
              className="input-field w-full mt-1 block"
            />
          </label>
          <button
            type="button" className="btn-primary !px-3 !py-1.5 text-sm flex items-center gap-1"
            onClick={() => simulate.mutate()} disabled={simulate.isPending}
          >
            <PlayIcon size={14} /> Simulate
          </button>
          <button
            type="button" className="btn-secondary !px-3 !py-1.5 text-sm"
            onClick={() => promote.mutate()} disabled={promote.isPending}
          >
            Promote
          </button>
          <button
            type="button" className="btn-secondary !px-3 !py-1.5 text-sm flex items-center gap-1"
            onClick={() => rollback.mutate()} disabled={rollback.isPending}
          >
            <RotateCcwIcon size={14} /> Rollback
          </button>
        </div>
        {sim && (
          <div className="mt-3 text-sm space-y-1">
            <p>
              {sim.runs_replayed} runs replayed: {sim.would_block} would block,{' '}
              {sim.would_park} would park, {sim.would_approve} would approve.
              Money saved {formatCost(sim.money_saved_usd)}.
            </p>
            {sim.flips.slice(0, 8).map((flip) => (
              <p key={flip.run_id} className="text-xs text-surface-500">
                <a className="text-primary-400" href={flip.trace_path}>run {flip.run_id.slice(0, 8)}</a>
                {' '}{flip.from} to {flip.to}: {flip.reason} ({formatCost(flip.cost_usd)})
              </p>
            ))}
          </div>
        )}
        {data && data.policy_versions.length > 0 && (
          <p className="text-xs text-surface-500 mt-2 flex items-center gap-1">
            <HistoryIcon size={12} />
            Policy versions: {data.policy_versions.map((v) => `v${v.version} (${v.status})`).join(', ')}
          </p>
        )}
      </section>

      {!agentId && (
        <section className="glass-panel p-5" aria-label="Cost truth">
          <h3 className="font-medium mb-2 flex items-center gap-2">
            <ReceiptIcon size={16} className="text-emerald-400" />
            Cost truth
          </h3>
          {data?.cost_truth.latest ? (
            <p className="text-sm mb-3">
              Last reconcile {data.cost_truth.last_reconcile_at?.slice(0, 10)}:{' '}
              {data.cost_truth.latest.provider} ours {formatCost(data.cost_truth.latest.our_total_usd)},
              provider {formatCost(data.cost_truth.latest.provider_total_usd)},
              status {data.cost_truth.latest.status}
              {data.cost_truth.latest.variance_pct != null &&
                `, variance ${data.cost_truth.latest.variance_pct}%`}
            </p>
          ) : (
            <p className="text-sm text-surface-500 mb-3">
              No reconcile yet. Provider total is unknown, not zero, until you reconcile.
            </p>
          )}
          <div className="flex flex-wrap gap-2 items-end">
            <label className="text-xs text-surface-500">
              Provider
              <input
                aria-label="Reconcile provider"
                value={provider} onChange={(e) => setProvider(e.target.value)}
                className="input-field w-32 mt-1 block"
              />
            </label>
            <label className="text-xs text-surface-500">
              Provider total USD (from bill)
              <input
                aria-label="Provider total"
                type="number" min="0" step="0.000001" value={providerTotal}
                onChange={(e) => setProviderTotal(e.target.value)}
                className="input-field w-40 mt-1 block"
              />
            </label>
            <button
              type="button" className="btn-secondary !px-3 !py-1.5 text-sm"
              onClick={() => reconcile.mutate()} disabled={reconcile.isPending}
            >
              Reconcile today
            </button>
          </div>
          {data && data.cost_truth.anomalies.length > 0 && (
            <div className="mt-3 space-y-1">
              {data.cost_truth.anomalies.slice(0, 5).map((anomaly) => (
                <p key={anomaly.run_id} className="text-xs text-amber-400">
                  Cost anomaly: run {anomaly.run_id.slice(0, 8)} cost {formatCost(anomaly.cost_usd)},
                  {' '}{anomaly.factor}x the agent p90 of {formatCost(anomaly.agent_p90_usd)}
                </p>
              ))}
            </div>
          )}
        </section>
      )}

      <section className="glass-panel p-5" aria-label="Incident mode">
        <h3 className="font-medium mb-2 flex items-center gap-2">
          <StopIcon size={16} className="text-red-400" />
          Incident mode
        </h3>
        <p className="text-sm text-surface-500 mb-3">
          Kill switch per agent, tool, connector, or API key. Takes effect on the next call;
          parked approvals for the target expire.
        </p>
        <div className="flex flex-wrap gap-2 items-end">
          <label className="text-xs text-surface-500">
            Kind
            <select
              aria-label="Kill kind"
              value={killKind} onChange={(e) => setKillKind(e.target.value)}
              className="input-field mt-1 block"
            >
              <option value="agent">agent</option>
              <option value="tool">tool</option>
              <option value="connector">connector</option>
              <option value="api_key">api_key</option>
            </select>
          </label>
          <label className="text-xs text-surface-500 flex-1 min-w-[180px]">
            Target id
            <input
              aria-label="Kill target id"
              value={killTarget} onChange={(e) => setKillTarget(e.target.value)}
              className="input-field w-full mt-1 block"
            />
          </label>
          <button
            type="button" className="btn-secondary !px-3 !py-1.5 text-sm flex items-center gap-1"
            onClick={() => kill.mutate()} disabled={!killTarget || kill.isPending}
          >
            <StopIcon size={14} /> Kill
          </button>
          <button
            type="button" className="btn-secondary !px-3 !py-1.5 text-sm flex items-center gap-1"
            onClick={() => evidence.mutate()} disabled={evidence.isPending}
          >
            <DownloadIcon size={14} /> Evidence pack
          </button>
        </div>
        {data && data.quarantines.length > 0 && (
          <div className="mt-3 space-y-2">
            {data.quarantines.map((row) => (
              <div
                key={row.id}
                className="flex flex-wrap items-center gap-3 py-2 px-3 rounded-xl bg-red-500/5 border border-red-500/10"
              >
                <span className="text-sm font-medium">
                  {row.kind}: {row.target_name || row.target_id}
                </span>
                <span className="text-xs text-surface-500 flex-1">
                  killed by {row.killed_by || 'admin'} at {row.killed_at?.slice(0, 19)}
                  {row.reason ? `, ${row.reason}` : ''}
                </span>
                <button
                  type="button" className="btn-secondary !px-2 !py-1 text-xs"
                  onClick={() => restore.mutate(row.id)}
                >
                  Restore
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="glass-panel p-5" aria-label="Import A2A agent">
        <h3 className="font-medium mb-2 flex items-center gap-2">
          <GlobeIcon size={16} className="text-primary-400" />
          Import an A2A agent
        </h3>
        <p className="text-sm text-surface-500 mb-3">
          Paste an agent card URL, or just the site origin and the
          /.well-known/agent-card.json path is added. The card is fetched
          through the SSRF guard and imported as a draft agent with its
          skills. Nothing runs until you review and activate the draft.
        </p>
        <div className="flex flex-wrap gap-2">
          <input
            type="url"
            placeholder="https://example.com or https://example.com/.well-known/agent-card.json"
            value={cardUrl}
            onChange={(e) => { setCardUrl(e.target.value); setImported(null) }}
            className="input-field flex-1 min-w-[240px]"
            data-testid="a2a-import-url"
            aria-label="A2A agent card URL"
          />
          <button
            type="button"
            className="btn-primary"
            disabled={!cardUrl.trim() || importCard.isPending}
            onClick={() => importCard.mutate()}
            data-testid="a2a-import"
          >
            {importCard.isPending ? 'Importing…' : 'Import as draft'}
          </button>
        </div>
        {imported && (
          <p className="text-sm text-surface-300 mt-3" data-testid="a2a-import-result">
            {imported}
          </p>
        )}
      </section>

      {agentId && (
        <section className="glass-panel p-5" aria-label="Agent identity">
          <h3 className="font-medium mb-2 flex items-center gap-2">
            <KeyIcon size={16} className="text-primary-400" />
            Agent identity
          </h3>
          <p className="text-sm text-surface-500 mb-3">
            {identity.data?.revoked
              ? 'Identity revoked. The next call fails until an admin restores it.'
              : latestIdentity
                ? `Scopes ${(latestIdentity.scopes || []).join(', ') || 'none'}, expires ${latestIdentity.expires_at?.slice(0, 19) || 'unknown'}, last used ${latestIdentity.last_used_at?.slice(0, 19) || 'never'}.`
                : 'No identity issued yet. One is minted per run with attenuated scopes.'}
          </p>
          <div className="flex flex-wrap gap-2">
            {identity.data?.revoked ? (
              <button
                type="button" className="btn-secondary !px-3 !py-1.5 text-sm"
                onClick={() => restoreIdentity.mutate()}
              >
                Restore identity
              </button>
            ) : (
              <button
                type="button" className="btn-secondary !px-3 !py-1.5 text-sm"
                onClick={() => revokeIdentity.mutate()}
              >
                Revoke identity
              </button>
            )}
            <button
              type="button" className="btn-secondary !px-3 !py-1.5 text-sm flex items-center gap-1"
              onClick={() => loadCard.mutate()}
            >
              <GlobeIcon size={14} /> A2A agent card
            </button>
          </div>
          {card != null && (
            <pre className="mt-3 text-xs overflow-x-auto rounded-xl bg-surface-900 p-3">
              {JSON.stringify(card, null, 2)}
            </pre>
          )}
        </section>
      )}
    </div>
  )
}
