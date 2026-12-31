import { formatDateTime } from '@/utils/datetime'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { keepPreviousData, useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ActivityIcon, AlertTriangleIcon, BarChart3Icon, ClockIcon, DollarSignIcon, DownloadIcon, ListOrderedIcon, PhoneIcon, PlusIcon, SendIcon, ShieldCheckIcon } from '@/components/Icons'
import api from '@/services/api'
import { formatDurationMs } from '@/utils/duration'
import { fetchAuditLogs, fetchTelemetryEvents, fetchTelemetryStats } from '@/services/graphql'
import { SkeletonStatCard } from '@/components/Skeleton'
import PageHeader from '@/components/PageHeader'
import CreateModal from '@/components/CreateModal'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import EmptyState from '@/components/EmptyState'
import TabBar, { type TabItem } from '@/components/TabBar'
import McpCalls from '@/components/mcp/McpCalls'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'
import { useIsGuest } from '@/utils/guest'
import { useAuthStore } from '@/stores/authStore'
import { apiErrorDetail } from '@/utils/apiError'
import { formatCostUsd } from '../utils/cost'

// ─── Shared table primitives ─────────────────────────────────────────
function Th({ children, className }: { children?: React.ReactNode; className?: string }) {
  return <th className={cn('px-4 py-3 text-left text-[10px] font-mono uppercase tracking-wider text-surface-500 font-medium whitespace-nowrap', className)}>{children}</th>
}
function Td({ children, className }: { children?: React.ReactNode; className?: string }) {
  return <td className={cn('px-4 py-3 text-sm whitespace-nowrap', className)}>{children}</td>
}

const sevBadge = (s: string) => cn(
  'inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wide border',
  s === 'error' || s === 'critical'
    ? 'text-red-400 bg-red-500/10 border-red-500/20'
    : s === 'warning'
      ? 'text-amber-400 bg-amber-500/10 border-amber-500/20'
      : 'text-sky-400 bg-sky-500/10 border-sky-500/20',
)

const actionBadge = (a: string) => cn(
  'inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wide border',
  a === 'delete'
    ? 'text-red-400 bg-red-500/10 border-red-500/20'
    : a === 'create'
      ? 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20'
      : a === 'update'
        ? 'text-amber-400 bg-amber-500/10 border-amber-500/20'
        : 'text-primary-400 bg-primary-500/10 border-primary-500/20',
)

interface Event { id: string; event_name: string; event_type: string; severity: string; duration_ms?: number; cost_usd?: number; created_at: string }
interface AuditLog { id: string; action: string; resource_type: string; resource_id?: string; created_at: string }

interface AuditChainExportData {
  format?: string
  rows?: unknown[]
  verification?: {
    ok?: boolean
    chained_rows?: number
    unchained_rows?: number
    broken?: string[]
    head_hash?: string | null
  }
}

function auditChainSummary(data: AuditChainExportData): string {
  const v = data.verification ?? {}
  const rows = Array.isArray(data.rows) ? data.rows.length : 0
  const head = v.head_hash ? ` Head ${String(v.head_hash).slice(0, 12)}...` : ''
  if (v.ok) {
    return `Chain verified: ${v.chained_rows ?? 0} chained rows, `
      + `${v.unchained_rows ?? 0} unchained rows from before the chain, `
      + `${rows} rows in the export.${head}`
  }
  const broken = (v.broken ?? []).slice(0, 5).join(', ')
  return `Chain verification failed: ${v.chained_rows ?? 0} chained rows, `
    + `${v.unchained_rows ?? 0} unchained rows, broken at ${broken || 'an unknown row'}.${head}`
}

/**
 * Export and verify the hash-chained audit log (#456). The endpoint
 * is superuser-only (require_superuser), so this renders only for
 * superusers, the same user.isSuperuser gate AdminTab uses. The
 * export is the full chain, not one workspace slice: a sliced
 * export reports linkage gaps where other workspaces' rows sit
 * between this workspace's rows.
 */
function AuditChainExport() {
  const isSuperuser = useAuthStore((state) => state.user?.isSuperuser)
  const [busy, setBusy] = useState('')
  const [summary, setSummary] = useState('')
  const [error, setError] = useState('')

  const run = async (download: boolean) => {
    setBusy(download ? 'export' : 'verify')
    setSummary('')
    setError('')
    try {
      const { data } = await api.get<AuditChainExportData>('/admin/audit-chain/export')
      setSummary(auditChainSummary(data))
      if (download) {
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = `agentos-audit-chain-${new Date().toISOString().slice(0, 10)}.json`
        a.click()
        URL.revokeObjectURL(url)
      }
    } catch (err) {
      setError(apiErrorDetail(err) || 'The audit chain export did not run.')
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="glass-panel p-5 space-y-3">
      <div>
        <h3 className="font-medium flex items-center gap-2">
          <ShieldCheckIcon size={16} className="text-primary-400" />
          Audit chain
        </h3>
        <p className="text-sm text-surface-400 mt-1">
          Every audit row commits to the previous row hash. Verify the chain here,
          or export it as JSON to check offline. Superuser only, full chain across workspaces.
          {!isSuperuser && ' You are not a superuser on this instance, so these controls are disabled.'}
        </p>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
        <button type="button" className="btn-secondary flex items-center justify-center gap-2"
          disabled={busy !== '' || !isSuperuser} onClick={() => void run(false)}>
          <ShieldCheckIcon size={15} /> {busy === 'verify' ? 'Verifying...' : 'Verify audit chain'}
        </button>
        <button type="button" className="btn-secondary flex items-center justify-center gap-2"
          disabled={busy !== '' || !isSuperuser} onClick={() => void run(true)}>
          <DownloadIcon size={15} /> {busy === 'export' ? 'Exporting...' : 'Export audit chain'}
        </button>
      </div>
      {summary && <p className="text-sm text-surface-300 break-words" aria-live="polite">{summary}</p>}
      {error && <p className="text-sm text-red-300 break-words" role="alert">{error}</p>}
    </div>
  )
}

type TelemetryTab = 'stats' | 'events' | 'audit' | 'calls'

const TELEMETRY_TABS: TabItem<TelemetryTab>[] = [
  { id: 'stats', label: 'Stats', icon: BarChart3Icon },
  { id: 'events', label: 'Events', icon: ActivityIcon },
  { id: 'audit', label: 'Audit Log', icon: ListOrderedIcon },
  // Moved from the MCP page: calls are events. Costs are spend, and
  // spend lives on the Budget page now, not a tab here.
  { id: 'calls', label: 'Calls', icon: PhoneIcon },
]

export default function Telemetry() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Telemetry" description="Select a workspace to view telemetry" wsId={wsId}>
      {(wsId) => <TelemetryContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function TelemetryContent({ wsId }: { wsId: string }) {
  const isGuest = useIsGuest()
  const qc = useQueryClient()
  // Tab lives in the URL so old /mcp?tab=calls links land here
  // instead of a blank page. An old ?tab=costs link lands on a
  // pointer to the Budget page, where spend lives now.
  const [searchParams, setSearchParams] = useSearchParams()
  const requested = searchParams.get('tab')
  const requestedCosts = requested === 'costs'
  const tab: TelemetryTab = TELEMETRY_TABS.some((t) => t.id === requested) ? (requested as TelemetryTab) : 'stats'
  // Per-run deep link (?run=<run_id>, e.g. from RunInspector): the events
  // list is filtered to that run's events (standalone runs carry the run
  // id as their event execution_id).
  const runFilter = searchParams.get('run') || ''
  const [sevFilter, setSevFilter] = useState('')
  const [showCreateEvent, setShowCreateEvent] = useState(false)
  const [eventForm, setEventForm] = useState({ event_name: '', event_type: 'custom', severity: 'info', body: '' })

  const { mutate: createEvent, isPending: creatingEvent } = useMutation({
    mutationFn: () => api.post(`/workspaces/${wsId}/events`, {
      event_name: eventForm.event_name,
      event_type: eventForm.event_type,
      severity: eventForm.severity,
      body: eventForm.body || undefined,
    }).then((r) => r.data),
    onSuccess: () => { qc.invalidateQueries({ queryKey: keys.telemetryEvents(wsId) }); qc.invalidateQueries({ queryKey: keys.telemetryStats(wsId) }); setShowCreateEvent(false); setEventForm({ event_name: '', event_type: 'custom', severity: 'info', body: '' }) },
  })

  const { data: stats, isLoading: statsLoading, isError: statsError, error: statsQueryError, refetch: refetchStats } = useQuery({
    queryKey: keys.telemetryStats(wsId),
    queryFn: () => fetchTelemetryStats({ workspaceId: wsId }),
    enabled: !!wsId,
  })

  const { data: events, isLoading: eventsLoading, isError: eventsError, error: eventsQueryError, refetch: refetchEvents } = useQuery({
    queryKey: keys.telemetryEvents(wsId, sevFilter, runFilter),
    queryFn: () => fetchTelemetryEvents({ workspaceId: wsId, severity: sevFilter || null, executionId: runFilter || null }),
    enabled: !!wsId,
    placeholderData: keepPreviousData,
  })

  const { data: auditLogs, isLoading: auditLoading, isError: auditError, error: auditQueryError, refetch: refetchAudit } = useQuery({
    queryKey: keys.auditLogs(wsId),
    queryFn: () => fetchAuditLogs({ workspaceId: wsId }),
    enabled: !!wsId,
  })

  // The page says last 7 days (#492): the lists must actually be
  // that window, not every event ever. A per-run deep link keeps
  // its run's events regardless of age.
  const sevenDaysAgo = Date.now() - 7 * 24 * 60 * 60 * 1000
  const inWindow = (iso: string) => {
    const t = Date.parse(iso)
    return Number.isNaN(t) || t >= sevenDaysAgo
  }
  const eventList: Event[] = (Array.isArray(events) ? events : []).filter(
    (e) => runFilter || inWindow(e.created_at),
  )
  const auditList: AuditLog[] = (Array.isArray(auditLogs) ? auditLogs : []).filter(
    (a) => inWindow(a.created_at),
  )


  return (
    <div className="space-y-6">
      <PageHeader
        title="Telemetry & Observability"
        subtitle="Events, audit logs and platform stats, last 7 days. Budget counts the calendar month in UTC, so its call total differs."
      />

      <TabBar
        tabs={TELEMETRY_TABS}
        active={tab}
        onChange={(t) => setSearchParams(runFilter ? { tab: t, run: runFilter } : { tab: t })}
      />

      {runFilter && tab === 'events' && (
        <div className="flex items-center gap-2 text-sm">
          <span className="chip text-primary-400 bg-primary-500/10 border-primary-500/30">
            Run <span className="font-mono">{runFilter.slice(0, 8)}</span>
          </span>
          <span className="text-surface-500 text-xs">Showing events for this run only.</span>
          <button
            onClick={() => setSearchParams({ tab: 'events' })}
            className="text-xs text-primary-400 hover:text-primary-300 underline underline-offset-2"
          >
            Clear run filter
          </button>
        </div>
      )}

      {tab === 'calls' && <McpCalls />}

      {requestedCosts && (
        <div className="glass-panel p-5">
          <h3 className="font-medium mb-1 flex items-center gap-2">
            <DollarSignIcon size={16} className="text-emerald-400" />
            Spend moved to Budget
          </h3>
          <p className="text-sm text-surface-400 mb-4">
            Costs used to live on this tab. The Budget page is the one home for spend now: limits, alerts, and the breakdown by model.
          </p>
            <Link to={isGuest ? '/login?next=/budget&reason=Budget+settings+need+an+account' : '/budget'} className="btn-primary inline-flex items-center gap-2">
            <DollarSignIcon size={15} />
            Open Budget
          </Link>
        </div>
      )}

      {tab === 'stats' && !requestedCosts && (
        <div>
          {statsLoading ? (
            // Same six-card grid as the loaded stats, so the page does
            // not flash the "No stats yet" empty state while loading.
            <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4 mb-6">
              {Array.from({ length: 6 }).map((_, i) => (
                <SkeletonStatCard key={i} />
              ))}
            </div>
          ) : stats ? (
            <>
              <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4 mb-6">
                <div className="card"><ActivityIcon size={18} className="text-primary-400 mb-2" /><p className="text-2xl font-bold">{stats.total_events}</p><p className="text-xs text-surface-500">Events (7d)</p></div>
                <div className="card"><AlertTriangleIcon size={18} className="text-red-400 mb-2" /><p className="text-2xl font-bold">{stats.errors}</p><p className="text-xs text-surface-500">Errors (7d)</p></div>
                {/* Spend lives on the Budget page now: this card links
                    there instead of showing a second cost total. */}
                <Link to={isGuest ? '/login?next=/budget&reason=Budget+settings+need+an+account' : '/budget'} className="card hover:border-emerald-500/40 transition-colors">
                  <DollarSignIcon size={18} className="text-emerald-400 mb-2" />
                  <p className="text-2xl font-bold">Budget</p>
                  <p className="text-xs text-surface-500">Spend, limits &amp; alerts</p>
                </Link>
                <div className="card"><ClockIcon size={18} className="text-amber-400 mb-2" /><p className="text-2xl font-bold">{formatDurationMs(stats.avg_duration_ms ?? 0)}</p><p className="text-xs text-surface-500">Avg Duration (7d)</p></div>
                <div className="card"><ListOrderedIcon size={18} className="text-sky-400 mb-2" /><p className="text-2xl font-bold">{stats.agent_runs ?? 0}</p><p className="text-xs text-surface-500">Agent Runs (7d)</p></div>
                <div className="card"><ActivityIcon size={18} className="text-violet-400 mb-2" /><p className="text-2xl font-bold">{(stats.llm_calls ?? 0).toLocaleString()}</p><p className="text-xs text-surface-500">LLM Calls · {(stats.total_tokens ?? 0).toLocaleString()} tokens (7d)</p></div>
              </div>

              {stats.events_by_type && Object.keys(stats.events_by_type).length > 0 && (
                <div className="glass-panel p-5">
                  <h3 className="font-medium mb-3">Events by Type</h3>
                  <div className="space-y-2">
                    {Object.entries(stats.events_by_type as Record<string, number>).map(([type, count]) => (
                      <div key={type} className="flex items-center justify-between py-1.5">
                        <span className="text-sm text-surface-300">{type}</span>
                        <div className="flex items-center gap-3">
                          <div className="w-24 h-2 rounded-full bg-surface-700 overflow-hidden">
                            <div className="h-full rounded-full bg-primary-500" style={{ width: `${Math.min(100, (count / Math.max(...Object.values(stats.events_by_type as Record<string, number>))) * 100)}%` }} />
                          </div>
                          <span className="text-sm font-medium text-surface-300 w-8 text-right">{count}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          ) : statsError ? (
            <div className="glass-panel p-12 text-center" role="alert"><BarChart3Icon className="w-12 h-12 text-red-400 mx-auto mb-3" /><h3 className="text-lg font-medium text-surface-200">Could not load stats</h3><p className="text-sm text-surface-500 mt-1 mb-4 break-words">{apiErrorDetail(statsQueryError) || 'The stats request failed. This is not an empty workspace.'}</p><button type="button" onClick={() => void refetchStats()} className="btn-primary inline-flex items-center gap-2">Retry</button></div>
          ) : (
            <div className="glass-panel p-12 text-center"><BarChart3Icon className="w-12 h-12 text-surface-600 mx-auto mb-3" /><h3 className="text-lg font-medium text-surface-400">No stats yet</h3><p className="text-sm text-surface-500 mt-1 mb-4">Stats appear once your agents run. Start with an agent to generate activity.</p><Link to="/agents" className="btn-primary inline-flex items-center gap-2">Run an agent</Link></div>
          )}
        </div>
      )}

      {tab === 'events' && (
        <div>
          <div className="flex items-center justify-between mb-4">          <div className="flex gap-2">
            {['', 'info', 'warning', 'error', 'critical'].map((s) => (
              <button key={s} onClick={() => setSevFilter(s)} className={cn('chip cursor-pointer hover:bg-surface-700 transition-colors', sevFilter === s && 'bg-primary-500/20 text-primary-400 border-primary-500/30')}>
                {s || 'All'}
              </button>
            ))}
          </div>
          {isGuest ? <Link to="/login?next=/telemetry&reason=Logging+events+needs+an+account" className="btn-primary flex items-center gap-1.5 text-xs py-1.5 px-3"><PlusIcon size={12} />Sign in to log</Link> : <button onClick={() => setShowCreateEvent(true)} className="btn-primary flex items-center gap-1.5 text-xs py-1.5 px-3"><PlusIcon size={12} />Log Event</button>}
        </div>

        {eventsLoading && eventList.length === 0 ? (
          <div className="glass-panel p-12 text-center" role="status"><p className="text-sm text-surface-500">Loading events...</p></div>
        ) : eventsError && eventList.length === 0 ? (
          <div className="glass-panel p-12 text-center" role="alert">
            <ActivityIcon size={24} className="mx-auto text-red-400 mb-3" />
            <h3 className="text-lg font-medium text-surface-200">Could not load events</h3>
            <p className="text-sm text-surface-500 mt-1 mb-4 break-words">{apiErrorDetail(eventsQueryError) || 'The events request failed. This is not an empty event list.'}</p>
            <button type="button" onClick={() => void refetchEvents()} className="btn-primary">Retry</button>
          </div>
        ) : eventList.length === 0 ? (
          <EmptyState
            icon={<ActivityIcon size={24} />}
            title="No events yet"
            description={isGuest ? 'No demo events yet. Events appear here as agents, workflows and tools run.' : 'Events appear here as your agents, workflows and tools run. Log a custom event to get started.'}
            action={isGuest ? (
              <Link to="/login?next=/telemetry&reason=Logging+events+needs+an+account" className="btn-primary flex items-center gap-1.5">
                <PlusIcon size={14} />Sign in to log an event
              </Link>
            ) : (
              <button onClick={() => setShowCreateEvent(true)} className="btn-primary flex items-center gap-1.5">
                <PlusIcon size={14} />Log your first event
              </button>
            )}
          />
        ) : (
          <div className="glass-panel overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr className="border-b border-white/[0.06] bg-white/[0.02]">
                    <Th>Event</Th>
                    <Th className="hidden md:table-cell">Type</Th>
                    <Th>Severity</Th>
                    <Th className="hidden text-right md:table-cell">Duration</Th>
                    <Th className="text-right">Cost</Th>
                    <Th className="hidden text-right lg:table-cell">Timestamp</Th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.04]">
                  {eventList.map((e) => (
                    <tr key={e.id} className="group hover:bg-white/[0.03] transition-colors duration-100">
                      <Td className="max-w-[280px]">
                        <span className="font-medium text-surface-200 truncate block">{e.event_name}</span>
                      </Td>
                      <Td className="hidden md:table-cell"><span className="text-surface-400">{e.event_type}</span></Td>
                      <Td><span className={sevBadge(e.severity)}>{e.severity}</span></Td>
                      <Td className="hidden text-right text-surface-400 tabular-nums md:table-cell">{formatDurationMs(e.duration_ms)}</Td>
                      <Td className="text-right text-surface-400 tabular-nums">{e.cost_usd != null ? `${formatCostUsd(e.cost_usd)}` : '-'}</Td>
                      <Td className="hidden text-right text-surface-500 text-xs lg:table-cell">
                        {e.created_at ? (
                          <span title={e.created_at}>{formatDateTime(e.created_at)}</span>
                        ) : '-'}
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

          {/* Create Event Modal */}
          {showCreateEvent && (
            <CreateModal
              title="Log Custom Event"
              onClose={() => setShowCreateEvent(false)}
              footer={
                <>
                  <button onClick={() => setShowCreateEvent(false)} className="btn-secondary">Cancel</button>
                  <button onClick={() => createEvent()} disabled={!eventForm.event_name.trim() || creatingEvent} className="btn-primary flex items-center justify-center gap-2">
                    {creatingEvent ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><SendIcon size={14} />Log</>}
                  </button>
                </>
              }
            >
                  <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Event Name</label><input type="text" placeholder="user.login" value={eventForm.event_name} onChange={(e) => setEventForm({ ...eventForm, event_name: e.target.value })} className="input-field" /></div>
                  <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Type</label><input type="text" placeholder="custom" value={eventForm.event_type} onChange={(e) => setEventForm({ ...eventForm, event_type: e.target.value })} className="input-field" /></div>
                  <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Severity</label>
                    <select value={eventForm.severity} onChange={(e) => setEventForm({ ...eventForm, severity: e.target.value })} className="input-field">
                      <option value="info">Info</option><option value="warning">Warning</option><option value="error">Error</option><option value="critical">Critical</option>
                    </select>
                  </div>
                  <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Body (message)</label><textarea value={eventForm.body} onChange={(e) => setEventForm({ ...eventForm, body: e.target.value })} className="input-field min-h-[60px] resize-none" rows={2} /></div>
            </CreateModal>
          )}
        </div>
      )}

      {tab === 'audit' && (
        <div className="space-y-4">
          <AuditChainExport />
          {auditLoading && auditList.length === 0 ? (
            <div className="glass-panel p-12 text-center" role="status"><p className="text-sm text-surface-500">Loading audit logs...</p></div>
          ) : auditError && auditList.length === 0 ? (
            <div className="glass-panel p-12 text-center" role="alert">
              <ListOrderedIcon size={24} className="mx-auto text-red-400 mb-3" />
              <h3 className="text-lg font-medium text-surface-200">Could not load audit logs</h3>
              <p className="text-sm text-surface-500 mt-1 mb-4 break-words">{apiErrorDetail(auditQueryError) || 'The audit request failed. This is not an empty audit trail.'}</p>
              <button type="button" onClick={() => void refetchAudit()} className="btn-primary">Retry</button>
            </div>
          ) : auditList.length === 0 ? (
          <EmptyState
            icon={<ListOrderedIcon size={24} />}
            title="No audit logs yet"
            description="Every create, update and delete in this workspace is recorded here for a full audit trail."
            action={
              <button onClick={() => setSearchParams(runFilter ? { tab: 'events', run: runFilter } : { tab: 'events' })} className="btn-primary flex items-center gap-1.5">
                <ActivityIcon size={14} />View events
              </button>
            }
          />
        ) : (
          <div className="glass-panel overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr className="border-b border-white/[0.06] bg-white/[0.02]">
                    <Th>Action</Th>
                    <Th>Resource</Th>
                    <Th className="hidden md:table-cell">Resource ID</Th>
                    <Th className="text-right">Timestamp</Th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.04]">
                  {auditList.map((l) => (
                    <tr key={l.id} className="group hover:bg-white/[0.03] transition-colors duration-100">
                      <Td><span className={actionBadge(l.action)}>{l.action}</span></Td>
                      <Td><span className="text-surface-200">{l.resource_type}</span></Td>
                      <Td className="hidden md:table-cell">
                        {l.resource_id ? (
                          <span className="text-xs text-surface-500 font-mono" title={l.resource_id}>{l.resource_id.slice(0, 12)}…</span>
                        ) : '-'}
                      </Td>
                      <Td className="text-right text-surface-500 text-xs">
                        {formatDateTime(l.created_at)}
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
          )}
        </div>
      )}
    </div>
  )
}
